"""An external LLM agent: the chat model from the environment, driving MCP tools.

This is the client a developer would write. It is given exactly what the runtime MCP
gateway publishes (tool name, description, inputSchema) and nothing else, runs the
model's tool calls against the gateway with an agent key, and feeds the results back
until the model answers in text.

The model comes from ``PONA_FLOW_CHAT_PROVIDER`` / ``PONA_FLOW_CHAT_API_KEY`` /
``PONA_FLOW_CHAT_MODEL`` (the same settings the in-app chat uses), and the provider table
and default model names are read from the product's own ``Engine/server/chat_models.py``,
so this file names no provider or model of its own. The ``PONA_FLOW_CHAT_*`` values are
registered secrets: the key travels in a request header and is scrubbed from every error
and transcript, and neither the provider nor the model name is written to a result.
"""

from __future__ import annotations

import ast
import json
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from qalib import config

OPENAI_STYLE = ("openai", "openai_compatible")
# Providers this client must never be pointed at the generateContent API for.
OTHER_APIS = ("anthropic", "local_llm")
ENGINE_MODELS_FILE = config.REPO_ROOT / "Engine" / "server" / "chat_models.py"


def engine_default_models() -> dict[str, str]:
    """The product's provider -> default model table (``_DEFAULT_MODELS``), read from its source."""
    tree = ast.parse(ENGINE_MODELS_FILE.read_text(encoding="utf-8"))
    for item in tree.body:
        if isinstance(item, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "_DEFAULT_MODELS" for target in item.targets
        ):
            table = ast.literal_eval(item.value)
            return {str(key): str(value) for key, value in table.items()}
    raise ModelUnavailable("the engine's chat model table (_DEFAULT_MODELS) was not found")


class ModelUnavailable(Exception):
    """No usable chat model in the environment (the scenario skips)."""


class ModelError(Exception):
    """The model endpoint refused or failed a request."""


@dataclass
class ModelSettings:
    provider: str
    model: str
    api_key: str
    base_url: str = ""
    api: str = "openai"  # "openai" (chat completions) or "generate_content"


def settings() -> ModelSettings:
    env = {**config.repo_env(), **os.environ}
    key = (env.get("PONA_FLOW_CHAT_API_KEY") or "").strip()
    if not key:
        raise ModelUnavailable("PONA_FLOW_CHAT_API_KEY is not set, so there is no model to act as the agent")
    provider = (env.get("PONA_FLOW_CHAT_PROVIDER") or "openai").strip().lower()
    defaults = engine_default_models()
    if provider not in defaults:
        provider = "openai"  # the engine's own fallback for a provider it does not know
    if provider in OPENAI_STYLE:
        api = "openai"
    else:
        # The key is only ever sent to the generateContent endpoint when the configured provider is
        # the engine's single provider that is neither OpenAI-style nor one of the other known APIs.
        native = [name for name in defaults if name not in OPENAI_STYLE + OTHER_APIS]
        if provider in OTHER_APIS or native != [provider]:
            raise ModelUnavailable("the harness agent client does not speak the configured chat provider's API")
        api = "generate_content"
    model = (env.get("PONA_FLOW_CHAT_MODEL") or "").strip() or defaults[provider]
    return ModelSettings(provider, model, key, (env.get("PONA_FLOW_CHAT_BASE_URL") or "").strip(), api)


def _clean_schema(schema: Any) -> Any:
    """generateContent function declarations reject a few JSON Schema keywords."""
    if isinstance(schema, dict):
        return {
            key: _clean_schema(value)
            for key, value in schema.items()
            if key not in ("additionalProperties", "$schema", "uniqueItems")
        }
    if isinstance(schema, list):
        return [_clean_schema(item) for item in schema]
    return schema


@dataclass
class Turn:
    tool: str
    arguments: dict[str, Any]
    result: str


@dataclass
class Transcript:
    turns: list[Turn] = field(default_factory=list)
    final_text: str = ""
    rounds: int = 0
    seconds: float = 0.0
    stopped: str = ""

    def render(self, names: dict[str, str] | None = None) -> str:
        names = names or {}
        lines = []
        for index, turn in enumerate(self.turns, start=1):
            label = names.get(turn.tool, turn.tool)
            lines.append(f"{index}. {label}({json.dumps(turn.arguments)})\n   -> {turn.result[:600]}")
        lines.append(f"\nfinal answer ({self.rounds} model rounds, {self.seconds:.1f}s): {self.final_text}")
        if self.stopped:
            lines.append(f"stopped: {self.stopped}")
        return "\n".join(lines)


class ToolAgent:
    """A minimal tool-calling loop over one provider API."""

    def __init__(self, model: ModelSettings, tools: list[dict[str, Any]], call_tool: Callable[[str, dict], str]):
        self.model = model
        self.tools = tools
        self.call_tool = call_tool
        self.http = httpx.Client(timeout=120)

    def close(self) -> None:
        self.http.close()

    def _scrub(self, text: str) -> str:
        return text.replace(self.model.api_key, "<chat-api-key>")

    def _post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        last = ""
        for attempt in range(3):
            try:
                response = self.http.post(url, headers=headers, json=body)
            except httpx.HTTPError as err:
                last = f"{type(err).__name__}: {self._scrub(str(err))}"
                time.sleep(2 * (attempt + 1))
                continue
            if response.status_code in (429, 500, 502, 503, 504):
                last = f"HTTP {response.status_code}: {self._scrub(response.text)[:300]}"
                time.sleep(3 * (attempt + 1))
                continue
            if response.status_code >= 400:
                raise ModelError(f"HTTP {response.status_code}: {self._scrub(response.text)[:500]}")
            return response.json()
        raise ModelError(f"the model endpoint kept failing: {last}")

    # -- generateContent API ------------------------------------------------

    def _run_generate_content(self, system: str, task: str, max_rounds: int) -> Transcript:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model.model}:generateContent"
        headers = {"x-goog-api-key": self.model.api_key}
        declarations = [
            {
                "name": tool["name"],
                "description": tool.get("description") or "",
                "parameters": _clean_schema(tool.get("inputSchema") or {"type": "object", "properties": {}}),
            }
            for tool in self.tools
        ]
        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": task}]}]
        transcript = Transcript()
        for _ in range(max_rounds):
            reply = self._post(
                url,
                headers,
                {
                    "systemInstruction": {"parts": [{"text": system}]},
                    "contents": contents,
                    "tools": [{"functionDeclarations": declarations}],
                },
            )
            transcript.rounds += 1
            candidate = (reply.get("candidates") or [{}])[0]
            content = candidate.get("content") or {}
            parts = content.get("parts") or []
            calls = [part["functionCall"] for part in parts if isinstance(part.get("functionCall"), dict)]
            if not calls:
                transcript.final_text = "".join(str(part.get("text") or "") for part in parts).strip()
                if not transcript.final_text:
                    transcript.stopped = f"empty reply (finishReason {candidate.get('finishReason')})"
                return transcript
            # The model turn is replayed verbatim: the API needs its thought signatures back.
            contents.append({"role": "model", "parts": parts})
            responses = []
            for call in calls:
                arguments = dict(call.get("args") or {})
                result = self.call_tool(str(call.get("name")), arguments)
                transcript.turns.append(Turn(str(call.get("name")), arguments, result))
                responses.append(
                    {"functionResponse": {"name": call.get("name"), "response": {"result": result[:6000]}}}
                )
            contents.append({"role": "user", "parts": responses})
        transcript.stopped = f"no final answer after {max_rounds} rounds"
        return transcript

    # -- OpenAI and compatible ---------------------------------------------

    def _run_openai(self, system: str, task: str, max_rounds: int) -> Transcript:
        base = (self.model.base_url or "https://api.openai.com/v1").rstrip("/")
        headers = {"Authorization": f"Bearer {self.model.api_key}"}
        tools = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description") or "",
                    "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
                },
            }
            for tool in self.tools
        ]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": task},
        ]
        transcript = Transcript()
        for _ in range(max_rounds):
            reply = self._post(
                f"{base}/chat/completions", headers, {"model": self.model.model, "messages": messages, "tools": tools}
            )
            transcript.rounds += 1
            message = (reply.get("choices") or [{}])[0].get("message") or {}
            calls = message.get("tool_calls") or []
            if not calls:
                transcript.final_text = str(message.get("content") or "").strip()
                return transcript
            messages.append(message)
            for call in calls:
                function = call.get("function") or {}
                try:
                    arguments = json.loads(function.get("arguments") or "{}")
                except ValueError:
                    arguments = {}
                result = self.call_tool(str(function.get("name")), arguments)
                transcript.turns.append(Turn(str(function.get("name")), arguments, result))
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": result[:6000]})
        transcript.stopped = f"no final answer after {max_rounds} rounds"
        return transcript

    def run(self, system: str, task: str, max_rounds: int = 24) -> Transcript:
        started = time.monotonic()
        runner = self._run_generate_content if self.model.api == "generate_content" else self._run_openai
        transcript = runner(system, task, max_rounds)
        transcript.seconds = time.monotonic() - started
        return transcript
