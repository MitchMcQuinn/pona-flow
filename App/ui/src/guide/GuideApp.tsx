import { FormEvent, useState } from "react";
import { AgentFace } from "../chat/AgentFace";
import { Markdown } from "../chat/Markdown";
import { guideApi } from "./api";
import { Wizard } from "./Wizard";
import "../styles.css";
import "./guide.css";

type ChatMessage = { role: "user" | "assistant"; content: string };

function shouldOpenWizard(): boolean {
  const params = new URLSearchParams(window.location.search);
  return Boolean(
    params.get("verify") || (params.get("checkout") === "success" && params.get("instance"))
  );
}

export function GuideApp() {
  const [wizardOpen, setWizardOpen] = useState(shouldOpenWizard);
  const [locked, setLocked] = useState(false);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function send(event?: FormEvent) {
    event?.preventDefault();
    const text = draft.trim();
    if (!text || busy) return;
    const next = [...messages, { role: "user" as const, content: text }];
    setMessages(next);
    setDraft("");
    setBusy(true);
    setError(null);
    try {
      const data = await guideApi("/api/guide/chat", { messages: next });
      setMessages([...next, { role: "assistant", content: String(data.reply || "") }]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "The guide could not reply.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={`guideShell${wizardOpen ? "" : " guideShell-landing"}`}>
      {wizardOpen ? (
        <header className="topbar">
          <div className="topbarStart">
            <span className="topbarSpaceName">pona flow</span>
          </div>
          <div className="topbarActions">
            {!locked ? (
              <button type="button" data-testid="guide-back" onClick={() => setWizardOpen(false)}>
                back to chat
              </button>
            ) : null}
          </div>
        </header>
      ) : null}
      <div className="guideStage">
        <section className="chatColumn guideChat" aria-label="chat">
          <div className="guideFace">
            <div className={`guideFaceBody screenFade${wizardOpen ? " guideFaceBody-wizard" : ""}`} key={wizardOpen ? "wizard" : "hello"}>
              {wizardOpen ? (
                <Wizard onLock={setLocked} />
              ) : (
                <>
                  <AgentFace />
                  <div className="guideHello">
                    <h1>hi im pona</h1>
                    <h2>your context wizard</h2>
                    <button
                      type="button"
                      className="guideStart"
                      data-testid="guide-get-started"
                      onClick={() => setWizardOpen(true)}
                    >
                      get started
                    </button>
                  </div>
                </>
              )}
            </div>
          </div>
          <div className="guideDivider" aria-hidden="true" />
          <header className="columnHead guideChatHead">
            <h1 className="chatTitle">chat with pona</h1>
          </header>
          <div className="chatTranscript">
            <div className="chatTranscriptInner">
              {messages.map((message, index) => (
                <article key={`${message.role}-${index}`} className={`chatMessage chatMessage-${message.role}`}>
                  {message.role === "assistant" ? (
                    <div className="chatMessageBody">
                      <Markdown text={message.content} />
                    </div>
                  ) : (
                    <p>{message.content}</p>
                  )}
                </article>
              ))}
              {busy ? <p className="muted">thinking...</p> : null}
              {error ? <p className="errorText">{error}</p> : null}
            </div>
          </div>
          <form
            className="chatComposer"
            onSubmit={(event) => void send(event)}
          >
            <textarea
              value={draft}
              rows={3}
              placeholder="ask about pona flow"
              aria-label="message"
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send();
                }
              }}
            />
            <button type="submit" className="btnPrimary" disabled={busy || !draft.trim()}>
              send
            </button>
          </form>
          <footer className="guideFooter">
            <a href="./docs.html">docs</a>
          </footer>
        </section>
      </div>
    </div>
  );
}
