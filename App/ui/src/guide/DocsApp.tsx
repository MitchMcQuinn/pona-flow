import { useEffect, useMemo, useState } from "react";
import { Markdown } from "../chat/Markdown";
import type { DocsCatalog, DocsTopic } from "./docs-types";
import "../styles.css";
import "./guide.css";
import "./docs.css";

function topicFromHash(topics: DocsTopic[]): string {
  const raw = window.location.hash.replace(/^#/, "").trim();
  if (raw && topics.some((topic) => topic.id === raw)) return raw;
  return topics[0]?.id || "";
}

export function DocsApp() {
  const [catalog, setCatalog] = useState<DocsCatalog | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState("");

  useEffect(() => {
    let cancelled = false;
    fetch("./docs-catalog.json")
      .then(async (response) => {
        if (!response.ok) throw new Error("Documentation catalog is missing.");
        return (await response.json()) as DocsCatalog;
      })
      .then((payload) => {
        if (cancelled) return;
        const topics = Array.isArray(payload.topics) ? payload.topics : [];
        setCatalog({ ...payload, topics });
        setActiveId(topicFromHash(topics));
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Could not load docs.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!catalog) return;
    const onHash = () => setActiveId(topicFromHash(catalog.topics));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, [catalog]);

  const topicById = useMemo(() => {
    const map = new Map<string, DocsTopic>();
    for (const topic of catalog?.topics || []) map.set(topic.id, topic);
    return map;
  }, [catalog]);

  const topic = topicById.get(activeId) || catalog?.topics[0];

  function openTopic(id: string) {
    if (!topicById.has(id)) return;
    setActiveId(id);
    window.history.replaceState(null, "", `#${id}`);
  }

  return (
    <div className="guideShell docsShell">
      <header className="topbar">
        <div className="topbarStart">
          <span className="topbarSpaceName">pona flow</span>
          <span className="docsEyebrow">docs</span>
        </div>
        <div className="topbarActions">
          <a className="docsHome" href="./guide.html">
            back to guide
          </a>
        </div>
      </header>
      <div className="docsStage">
        <nav className="docsNav" aria-label="topics">
          {(catalog?.topics || []).map((item) => (
            <button
              key={item.id}
              type="button"
              className={item.id === topic?.id ? "docsNavItem docsNavItem-active" : "docsNavItem"}
              onClick={() => openTopic(item.id)}
            >
              <span>{item.title}</span>
              <small>{item.summary}</small>
            </button>
          ))}
        </nav>
        <article className="docsArticle">
          {error ? <p className="errorText">{error}</p> : null}
          {!error && !topic ? <p className="muted">loading docs...</p> : null}
          {topic ? (
            <>
              <h1>{topic.title}</h1>
              <p className="docsLead">{topic.summary}</p>
              <div className="docsBody">
                <Markdown text={topic.body} />
              </div>
              {topic.related.length ? (
                <section className="docsRelated" aria-label="related topics">
                  <h2>Related</h2>
                  <ul>
                    {topic.related.map((id) => {
                      const related = topicById.get(id);
                      if (!related) return null;
                      return (
                        <li key={id}>
                          <button type="button" onClick={() => openTopic(id)}>
                            {related.title}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </section>
              ) : null}
              <p className="docsCta">
                If this matches the work you have,{" "}
                <a href="./guide.html">get started</a> from the guide.
              </p>
            </>
          ) : null}
        </article>
      </div>
    </div>
  );
}
