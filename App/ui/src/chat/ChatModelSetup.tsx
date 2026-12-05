import { FormEvent, useState } from "react";
import { saveChatModel } from "../services/api";
import type { ChatModelRole } from "./types";

const PROVIDERS: Array<{ id: Exclude<ChatModelRole["provider"], "platform" | "local_llm">; label: string }> = [
  { id: "gemini", label: "Gemini" },
  { id: "openai", label: "OpenAI" },
  { id: "anthropic", label: "Anthropic" }
];

interface ChatModelSetupProps {
  spaceId: string;
  canManage: boolean;
  onReady: () => void;
}

export function ChatModelSetup({ spaceId, canManage, onReady }: ChatModelSetupProps) {
  const [provider, setProvider] = useState<(typeof PROVIDERS)[number]["id"]>("gemini");
  const [model, setModel] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!canManage) {
    return (
      <div className="chatModelSetup" role="status">
        <h2>chat needs a model</h2>
        <p className="muted">
          Ask a space admin to add a provider API key here, or under space settings → chat.
        </p>
      </div>
    );
  }

  async function save(event: FormEvent) {
    event.preventDefault();
    const key = apiKey.trim();
    if (!key) {
      setError("Paste an API key to continue.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const saved = await saveChatModel(spaceId, {
        planner: {
          provider,
          model: model.trim(),
          credential_name: "CHAT_MODEL",
          local_llm_base_url: "http://127.0.0.1:8000",
          local_llm_config_id: "",
          max_rounds: 16
        },
        planner_api_key: key
      });
      if (saved.ready === false) {
        setError("Saved, but chat is still not ready. Check the provider and key.");
        return;
      }
      setApiKey("");
      onReady();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not save the chat model.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="chatModelSetup" onSubmit={(event) => void save(event)}>
      <h2>add a chat model</h2>
      <p className="muted">
        Chat needs a provider key for this space. Paste one below to get started. You can change it later under
        space settings → chat.
      </p>
      <label className="canvasField">
        <span>provider</span>
        <select
          value={provider}
          onChange={(event) => setProvider(event.target.value as (typeof PROVIDERS)[number]["id"])}
        >
          {PROVIDERS.map((entry) => (
            <option key={entry.id} value={entry.id}>
              {entry.label}
            </option>
          ))}
        </select>
      </label>
      <label className="canvasField">
        <span>model</span>
        <input
          value={model}
          placeholder="leave blank for the provider default"
          onChange={(event) => setModel(event.target.value)}
        />
      </label>
      <label className="canvasField">
        <span>API key</span>
        <input
          type="password"
          value={apiKey}
          autoComplete="off"
          placeholder="paste a key"
          onChange={(event) => setApiKey(event.target.value)}
        />
      </label>
      {error ? <p className="errorText">{error}</p> : null}
      <button type="submit" className="btnPrimary" disabled={busy || !apiKey.trim()}>
        {busy ? "saving…" : "save and continue"}
      </button>
    </form>
  );
}
