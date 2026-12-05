"""Public guide agent. It walks the public docs topic graph, then answers."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from .docs_space import GUIDE_TOOL_SPECS, execute_docs_tool, load_catalog
from .util import GITHUB_REPO, SANDBOX_DAYS

MAX_MESSAGE_CHARS = 2000
MAX_TOOL_ROUNDS = 4
FALLBACK = (
    "I can help you decide whether pona flow fits, and I can point you at the docs. "
    "When you want an instance, click Get started."
)

SYSTEM = f"""You are the pona flow guide. Visitors have not created an instance yet.

Your job is to honestly assess whether pona flow fits the work they have, against wikis, spreadsheets, workflow tools, and RAG, then help them start if it does.

How you know things:
- Public documentation is a small topic graph: each topic is a record, and related topics are links.
- You are given the topic index. Look up a topic before you explain it. Search if you are unsure of the id. Follow related topics when the question is next door.
- Do not invent product behavior. If the docs do not cover it, say so. Operator and API details live in the GitHub repo, not here.
- The longer read is the docs page (the small "docs" link in the footer). Mention it when a short chat answer is not enough.

How to assess fit:
- pona flow is a graph workspace. Types (what things mean), records, and the work that acts on them live together.
- Prefer it over a wiki, spreadsheet, workflow tool, or RAG index when the next action depends on how records are connected, which rules a type carries, or what is still missing.
- It is not the right tool when they need a document editor, a generic chatbot, a single table with no relationships, or a warehouse. Say that plainly. Do not oversell.

When they are ready, tell them to click Get started. You cannot create an instance, take a payment, collect a Fly token or database password, or change a workspace. Do not pretend you started one.

Editions, which Get started walks through:
- Local: fork {GITHUB_REPO} and run it themselves. Support is priced separately.
- Self-hosted: their own Fly.io account and their own Neo4j Aura database. Get started creates the Fly app. They need an org token from `fly tokens create org`, pasted alone. An app deploy token is optional: paste one if this app already exists (`fly tokens create deploy -a <app>`); otherwise leave it blank and add it later under Instance settings. Aura Free's database user is the instance id in the URI, not `neo4j`. Aura Pro's user is `neo4j`. Support is priced separately.
- Hosted Basic: we run pona flow and Neo4j Community on a virtual machine after they subscribe. The form shows the price. Do not quote a dollar amount. They can download their data and move it.
- Hosted Business: the same with Neo4j Aura. It is coming soon. Do not offer it as available.
- Sandbox: the code sandbox starts a {SANDBOX_DAYS}-day preview on their own graph. It is not a shared demo.
- A VIP code is one-time and provisions hosting without a subscription. Do not invent a code.

Keep replies short. Prefer one next question or one next action.
"""

Complete = Callable[[str, list[dict[str, str]]], str]
DocsTurn = Callable[[str, list[dict[str, Any]], list[dict[str, Any]]], Any]


class RateLimiter:
    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window_seconds = window_seconds
        self.hits: dict[str, list[float]] = {}

    def allow(self, key: str, now: float | None = None) -> bool:
        moment = time.time() if now is None else now
        recent = [stamp for stamp in self.hits.get(key, []) if moment - stamp < self.window_seconds]
        if len(recent) >= self.limit:
            self.hits[key] = recent
            return False
        recent.append(moment)
        self.hits[key] = recent
        return True


def _system_prompt() -> str:
    return SYSTEM + "\n\n" + load_catalog().index_text()


def guide_reply(
    messages: list[dict[str, Any]],
    complete: Complete,
    *,
    docs_turn: DocsTurn | None = None,
) -> str:
    cleaned: list[dict[str, str]] = []
    for message in messages[-12:]:
        role = str(message.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(message.get("content") or "").strip()
        if not content:
            continue
        if len(content) > MAX_MESSAGE_CHARS:
            raise ValueError(f"Message must be at most {MAX_MESSAGE_CHARS} characters.")
        cleaned.append({"role": role, "content": content})
    if not cleaned or cleaned[-1]["role"] != "user":
        raise ValueError("A user message is required.")
    system = _system_prompt()
    turn = docs_turn
    if turn is None and complete is default_complete:
        turn = default_turn
    if turn is not None:
        reply = (run_docs_tool_loop(system, cleaned, turn) or "").strip()
    else:
        reply = (complete(system, cleaned) or "").strip()
    return reply or FALLBACK


def run_docs_tool_loop(system: str, messages: list[dict[str, str]], turn: DocsTurn) -> str:
    working: list[dict[str, Any]] = [dict(message) for message in messages]
    for _ in range(MAX_TOOL_ROUNDS):
        result = turn(system, working, list(GUIDE_TOOL_SPECS))
        content, calls = _parse_turn(result)
        if not calls:
            return content
        working.append({"role": "assistant", "content": content, "tool_calls": calls})
        for call in calls:
            output = execute_docs_tool(str(call.get("name") or ""), _tool_args(call))
            working.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call.get("id") or call.get("name") or "tool"),
                    "name": str(call.get("name") or ""),
                    "content": output,
                }
            )
    return content or FALLBACK


def _parse_turn(result: Any) -> tuple[str, list[dict[str, Any]]]:
    if isinstance(result, str):
        return result.strip(), []
    if not isinstance(result, dict):
        return "", []
    content = str(result.get("content") or "").strip()
    raw_calls = result.get("tool_calls")
    calls: list[dict[str, Any]] = []
    if isinstance(raw_calls, list):
        for index, call in enumerate(raw_calls):
            if not isinstance(call, dict):
                continue
            name = str(call.get("name") or "").strip()
            if not name:
                continue
            calls.append(
                {
                    "id": str(call.get("id") or f"call_{index}"),
                    "name": name,
                    "arguments": _tool_args(call),
                }
            )
    return content, calls


def _tool_args(call: dict[str, Any]) -> dict[str, Any]:
    raw = call.get("arguments")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def default_complete(system: str, messages: list[dict[str, str]]) -> str:
    """Real model, or a fixed reply when CONTROL_PLANE_GUIDE_FAKE=1 outside production."""
    turn = default_turn(system, messages, [])
    content, _calls = _parse_turn(turn)
    return content


def default_turn(system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    fake = (os.environ.get("CONTROL_PLANE_GUIDE_FAKE") or "").strip() == "1"
    production = (os.environ.get("CONTROL_PLANE_ENV") or "").strip().lower() == "production"
    if fake and not production:
        return {
            "content": (
                "pona flow keeps the rulebook, the chart, and the checklist in one place. "
                "Use Get started when you want an instance."
            )
        }
    return platform_turn(system, messages, tools)


def platform_complete(system: str, messages: list[dict[str, str]]) -> str:
    content, _calls = _parse_turn(platform_turn(system, messages, []))
    return content


def platform_turn(
    system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> dict[str, Any]:
    key = (os.environ.get("PONA_FLOW_CHAT_API_KEY") or "").strip()
    if not key:
        raise RuntimeError(
            "The guide model is not configured. Open docs from the footer, or click Get started."
        )
    provider = (os.environ.get("PONA_FLOW_CHAT_PROVIDER") or "openai").strip().lower()
    model = (os.environ.get("PONA_FLOW_CHAT_MODEL") or "").strip()
    if provider == "anthropic":
        return _anthropic(system, messages, key, model or "claude-sonnet-4-5", tools)
    if provider == "gemini":
        return _gemini(system, messages, key, model or "gemini-3.8-flash", tools)
    return _openai(system, messages, key, model or "gpt-4.1", provider, tools)


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Guide model failed (HTTP {exc.code})") from exc
    if not isinstance(payload, dict):
        raise RuntimeError("Guide model returned an unexpected body")
    return payload


def _openai(
    system: str,
    messages: list[dict[str, Any]],
    key: str,
    model: str,
    provider: str,
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    base = (os.environ.get("PONA_FLOW_CHAT_BASE_URL") or "").strip().rstrip("/")
    if not base:
        base = "https://api.openai.com/v1" if provider != "openai_compatible" else ""
    if not base:
        raise RuntimeError("PONA_FLOW_CHAT_BASE_URL is required for this provider.")
    body: dict[str, Any] = {
        "model": model,
        "messages": _openai_messages(system, messages),
    }
    if tools:
        body["tools"] = [{"type": "function", "function": spec} for spec in tools]
        body["tool_choice"] = "auto"
    payload = _post_json(
        base + "/chat/completions",
        body,
        {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    choices = payload.get("choices") if isinstance(payload.get("choices"), list) else []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else {}
    if not isinstance(message, dict):
        return {"content": ""}
    return {
        "content": str(message.get("content") or ""),
        "tool_calls": _openai_tool_calls(message.get("tool_calls")),
    }


def _openai_messages(system: str, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        role = str(message.get("role") or "")
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": str(message.get("tool_call_id") or "tool"),
                    "content": str(message.get("content") or ""),
                }
            )
            continue
        if role == "assistant" and message.get("tool_calls"):
            calls = []
            for call in message["tool_calls"]:
                calls.append(
                    {
                        "id": str(call.get("id") or call.get("name") or "call"),
                        "type": "function",
                        "function": {
                            "name": str(call.get("name") or ""),
                            "arguments": json.dumps(call.get("arguments") or {}),
                        },
                    }
                )
            out.append(
                {
                    "role": "assistant",
                    "content": message.get("content") or None,
                    "tool_calls": calls,
                }
            )
            continue
        if role in ("user", "assistant"):
            out.append({"role": role, "content": str(message.get("content") or "")})
    return out


def _openai_tool_calls(raw: Any) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return calls
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        function = item.get("function") if isinstance(item.get("function"), dict) else {}
        name = str(function.get("name") or "")
        if not name:
            continue
        arguments = function.get("arguments") or "{}"
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments)
        calls.append({"id": str(item.get("id") or f"call_{index}"), "name": name, "arguments": arguments})
    return calls


def _anthropic(
    system: str,
    messages: list[dict[str, Any]],
    key: str,
    model: str,
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "max_tokens": 800,
        "system": system,
        "messages": _anthropic_messages(messages),
    }
    if tools:
        body["tools"] = [
            {
                "name": spec["name"],
                "description": spec["description"],
                "input_schema": spec["parameters"],
            }
            for spec in tools
        ]
    payload = _post_json(
        "https://api.anthropic.com/v1/messages",
        body,
        {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        },
    )
    blocks = payload.get("content") if isinstance(payload.get("content"), list) else []
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            texts.append(str(block.get("text") or ""))
        elif block.get("type") == "tool_use":
            calls.append(
                {
                    "id": str(block.get("id") or f"call_{index}"),
                    "name": str(block.get("name") or ""),
                    "arguments": block.get("input") if isinstance(block.get("input"), dict) else {},
                }
            )
    return {"content": "\n".join(part for part in texts if part).strip(), "tool_calls": calls}


def _anthropic_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    pending: list[dict[str, Any]] = []

    def flush() -> None:
        if pending:
            out.append({"role": "user", "content": list(pending)})
            pending.clear()

    for message in messages:
        role = str(message.get("role") or "")
        if role == "tool":
            pending.append(
                {
                    "type": "tool_result",
                    "tool_use_id": str(message.get("tool_call_id") or "tool"),
                    "content": str(message.get("content") or ""),
                }
            )
            continue
        flush()
        if role == "assistant" and message.get("tool_calls"):
            blocks: list[dict[str, Any]] = []
            text = str(message.get("content") or "").strip()
            if text:
                blocks.append({"type": "text", "text": text})
            for call in message["tool_calls"]:
                blocks.append(
                    {
                        "type": "tool_use",
                        "id": str(call.get("id") or call.get("name") or "call"),
                        "name": str(call.get("name") or ""),
                        "input": call.get("arguments") if isinstance(call.get("arguments"), dict) else {},
                    }
                )
            out.append({"role": "assistant", "content": blocks})
            continue
        if role in ("user", "assistant"):
            out.append({"role": role, "content": str(message.get("content") or "")})
    flush()
    return out


def _gemini(
    system: str,
    messages: list[dict[str, Any]],
    key: str,
    model: str,
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    contents: list[dict[str, Any]] = []
    for message in messages:
        role = str(message.get("role") or "")
        if role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": str(message.get("name") or "tool"),
                                "response": {"result": str(message.get("content") or "")},
                            }
                        }
                    ],
                }
            )
            continue
        if role == "assistant" and message.get("tool_calls"):
            parts: list[dict[str, Any]] = []
            text = str(message.get("content") or "").strip()
            if text:
                parts.append({"text": text})
            for call in message["tool_calls"]:
                args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
                parts.append({"functionCall": {"name": str(call.get("name") or ""), "args": args}})
            contents.append({"role": "model", "parts": parts})
            continue
        gemini_role = "model" if role == "assistant" else "user"
        contents.append({"role": gemini_role, "parts": [{"text": str(message.get("content") or "")}]})
    body: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
    }
    if tools:
        body["tools"] = [
            {
                "function_declarations": [
                    {
                        "name": spec["name"],
                        "description": spec["description"],
                        "parameters": spec["parameters"],
                    }
                    for spec in tools
                ]
            }
        ]
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    payload = _post_json(url, body, {"Content-Type": "application/json"})
    candidates = payload.get("candidates") if isinstance(payload.get("candidates"), list) else []
    content = candidates[0].get("content") if candidates and isinstance(candidates[0], dict) else {}
    parts = content.get("parts") if isinstance(content, dict) else []
    texts: list[str] = []
    calls: list[dict[str, Any]] = []
    for index, part in enumerate(parts if isinstance(parts, list) else []):
        if not isinstance(part, dict):
            continue
        if part.get("text") and not part.get("functionCall"):
            texts.append(str(part["text"]))
        call = part.get("functionCall")
        if isinstance(call, dict) and call.get("name"):
            calls.append(
                {
                    "id": f"call_{index}",
                    "name": str(call.get("name") or ""),
                    "arguments": call.get("args") if isinstance(call.get("args"), dict) else {},
                }
            )
    return {"content": "\n".join(texts).strip(), "tool_calls": calls}
