import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  acceptChatBatch,
  addChatStackItem,
  ChatRequestError,
  confirmChatPlan,
  fetchChatModel,
  fetchChatThread,
  fetchChatThreads,
  rejectChatBatch,
  setActiveChatStackItem,
  streamChatTurn,
  updateChatStackItem,
  warmChatSession
} from "../services/api";
import { applyChatIntents, isChatAuthoringKind, preflightChatItems, previewChatIntent } from "@pona-flow/authoring";
import uiPersistence from "../services/uiPersistence";
import { followUpPrompt } from "./followUp";
import { isInsightKind, resolveInsight, visibleCanvasId, type InsightRequest } from "./insight";
import { chooseThreadToRestore } from "./restoreThread";
import type { ChatMessage, ChatStackItem, ChatThreadSummary } from "./types";

interface Options {
  spaceId: string | null;
  /** Refresh sequences, events, and consoles after a batch lands. */
  onApplied?: () => void;
  /** The batch created a space; switch the workbench into it. */
  onSpaceCreated?: (spaceId: string) => void;
}

export function useChatSession({ spaceId, onApplied, onSpaceCreated }: Options) {
  const [threadId, setThreadId] = useState<string | null>(null);
  const [threads, setThreads] = useState<ChatThreadSummary[]>([]);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [stack, setStack] = useState<ChatStackItem[]>([]);
  const [activeStackId, setActiveStackId] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const [queued, setQueued] = useState<string | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [needsModelSetup, setNeedsModelSetup] = useState(false);
  const [turnStatus, setTurnStatus] = useState<"idle" | "running">("idle");
  const [insight, setInsight] = useState<InsightRequest | null>(null);
  const threadIdRef = useRef<string | null>(null);
  const secretsRef = useRef<Record<string, string>>({});
  const openerRef = useRef<{ spaceId: string; prompt: string } | null>(null);
  const warmRef = useRef<{ spaceId: string; promise: Promise<void> } | null>(null);
  const composerFocusedRef = useRef(false);
  const spaceGen = useRef(0);
  const userActedRef = useRef(false);
  const spaceIdRef = useRef(spaceId);
  threadIdRef.current = threadId;
  spaceIdRef.current = spaceId;
  const onAppliedRef = useRef(onApplied);
  const onSpaceCreatedRef = useRef(onSpaceCreated);
  onAppliedRef.current = onApplied;
  onSpaceCreatedRef.current = onSpaceCreated;

  const pending = messages.some((message) => message.batch?.status === "pending");

  const applyThread = useCallback((thread: Awaited<ReturnType<typeof fetchChatThread>>) => {
    setThreadId(thread.id);
    threadIdRef.current = thread.id;
    if (spaceIdRef.current) uiPersistence.setChatThreadId(spaceIdRef.current, thread.id);
    setMessages(thread.messages);
    setStack(thread.stack);
    setActiveStackId(visibleCanvasId(thread.stack, thread.active_stack_item_id));
    setInsight((current) => {
      if (!current) return null;
      if (thread.messages.some((message) => message.id === current.messageId)) return current;
      const last = [...thread.messages].reverse().find((message) => message.role === "assistant");
      return last ? { ...current, messageId: last.id } : null;
    });
    setTurnStatus(thread.turn_status);
  }, []);

  const reloadThreads = useCallback(async (currentSpaceId: string) => {
    const rows = await fetchChatThreads(currentSpaceId);
    setThreads(rows);
  }, []);

  const warmSession = useCallback(() => {
    if (!spaceId || threadIdRef.current) return;
    if (warmRef.current?.spaceId === spaceId) return;
    const current = spaceId;
    const promise = warmChatSession(current).then(() => undefined).catch(() => undefined);
    warmRef.current = { spaceId: current, promise };
  }, [spaceId]);

  useEffect(() => {
    spaceGen.current += 1;
    threadIdRef.current = null;
    warmRef.current = null;
    userActedRef.current = false;
    setThreadId(null);
    setMessages([]);
    setStack([]);
    setActiveStackId(null);
    setInsight(null);
    setQueued(null);
    setDraft("");
    setError(null);
    setNeedsModelSetup(false);
    setTurnStatus("idle");
    if (spaceId && composerFocusedRef.current) warmSession();
    if (!spaceId) {
      setThreads([]);
      return;
    }
    let cancelled = false;
    fetchChatThreads(spaceId)
      .then(async (rows) => {
        if (cancelled) return;
        setThreads(rows);
        if (userActedRef.current || threadIdRef.current) return;
        const restoreId = chooseThreadToRestore(rows, uiPersistence.getChatThreadId(spaceId));
        if (!restoreId) return;
        try {
          const thread = await fetchChatThread(spaceId, restoreId);
          if (cancelled || userActedRef.current || threadIdRef.current) return;
          applyThread(thread);
        } catch {
          // The saved thread is gone; leave the chat empty.
        }
      })
      .catch(() => {
        if (!cancelled) setThreads([]);
      });
    fetchChatModel(spaceId)
      .then((model) => {
        if (!cancelled) setNeedsModelSetup(model.ready === false);
      })
      .catch(() => {
        // Keep the composer; a send will surface the real error.
        if (!cancelled) setNeedsModelSetup(false);
      });
    return () => {
      cancelled = true;
    };
  }, [spaceId, warmSession, applyThread]);

  const send = useCallback(
    async (text: string, options?: { bypassPending?: boolean; hidden?: boolean }) => {
      const content = text.trim();
      if (!spaceId || !content || streaming) return;
      userActedRef.current = true;
      if (pending && !options?.bypassPending) {
        setQueued(content);
        setDraft("");
        return;
      }
      if (!options?.hidden) {
        setError(null);
        setDraft("");
      }
      const generation = spaceGen.current;
      setStreaming(true);
      const localUser: ChatMessage | null = options?.hidden
        ? null
        : {
            id: `local-user-${Date.now()}`,
            role: "user",
            content,
            tool_calls: [],
            batch: null
          };
      const localAssistantId = `local-assistant-${Date.now()}`;
      setMessages((current) => [
        ...current,
        ...(localUser ? [localUser] : []),
        { id: localAssistantId, role: "assistant", content: "", tool_calls: [], batch: null }
      ]);
      let assistant = "";
      const tools: ChatMessage["tool_calls"] = [];
      try {
        if (!options?.hidden && !threadIdRef.current) {
          const warm = warmRef.current;
          if (warm?.spaceId === spaceId) await warm.promise;
        }
        if (generation !== spaceGen.current) {
          setMessages((current) =>
            current.filter((message) => message.id !== localUser?.id && message.id !== localAssistantId)
          );
          return;
        }
        await streamChatTurn(spaceId, { threadId: threadIdRef.current, content }, (event) => {
          if (event.event === "start") {
            threadIdRef.current = event.data.thread_id;
            setThreadId(event.data.thread_id);
            uiPersistence.setChatThreadId(spaceId, event.data.thread_id);
          } else if (event.event === "text") {
            assistant += event.data.delta;
            const next = assistant;
            setMessages((current) =>
              current.map((message) =>
                message.id === localAssistantId ? { ...message, content: next } : message
              )
            );
          } else if (event.event === "tool" && event.data.status === "done") {
            tools.push({
              name: event.data.name,
              status: "done",
              summary: event.data.summary,
              read_index: event.data.read_index
            });
            const nextTools = [...tools];
            setMessages((current) =>
              current.map((message) =>
                message.id === localAssistantId ? { ...message, tool_calls: nextTools } : message
              )
            );
          } else if (event.event === "canvas" || event.event === "canvas_update") {
            const item = event.data.item;
            setStack((current) => {
              const index = current.findIndex((entry) => entry.id === item.id);
              if (index < 0) return [...current, item];
              const next = current.slice();
              next[index] = item;
              return next;
            });
            if (event.event === "canvas" && !isInsightKind(item.kind)) setActiveStackId(item.id);
          } else if (event.event === "error") {
            const message = event.data.message;
            setError(message);
            if (/not configured/i.test(message)) setNeedsModelSetup(true);
          }
        });
        if (threadIdRef.current) {
          const thread = await fetchChatThread(spaceId, threadIdRef.current);
          applyThread(thread);
          void reloadThreads(spaceId);
        }
      } catch (caught) {
        setMessages((current) =>
          current.filter((message) => message.id !== localUser?.id && message.id !== localAssistantId)
        );
        if (options?.hidden) {
          const message = caught instanceof Error ? caught.message : "Chat request failed";
          setError(message);
          if (/not configured/i.test(message)) setNeedsModelSetup(true);
        } else if (caught instanceof ChatRequestError && caught.status === 409 && caught.message === "batch_pending") {
          setQueued(content);
        } else {
          const message = caught instanceof Error ? caught.message : "Chat request failed";
          setError(message);
          if (/not configured/i.test(message)) setNeedsModelSetup(true);
          setDraft(content);
        }
      } finally {
        setStreaming(false);
      }
    },
    [applyThread, pending, reloadThreads, spaceId, streaming]
  );

  function markModelReady() {
    setNeedsModelSetup(false);
    setError(null);
  }

  function noteComposerFocus(focused: boolean) {
    composerFocusedRef.current = focused;
    if (focused) warmSession();
  }

  useEffect(() => {
    const opener = openerRef.current;
    if (!spaceId || streaming || !opener || opener.spaceId !== spaceId) return;
    const prompt = opener.prompt;
    // After a space switch, wait until the reset effect has cleared the previous thread.
    const timer = window.setTimeout(() => {
      if (openerRef.current?.prompt !== prompt || openerRef.current.spaceId !== spaceId) return;
      openerRef.current = null;
      void send(prompt, { bypassPending: true, hidden: true });
    }, 0);
    return () => window.clearTimeout(timer);
  }, [spaceId, streaming, send]);

  const reloadOpenThread = useCallback(async () => {
    if (!spaceId || !threadIdRef.current) return;
    const thread = await fetchChatThread(spaceId, threadIdRef.current);
    applyThread(thread);
  }, [applyThread, spaceId]);

  useEffect(() => {
    if (!spaceId || !threadId || streaming || turnStatus !== "running") return;
    const timer = window.setInterval(() => {
      void reloadOpenThread();
    }, 1000);
    return () => window.clearInterval(timer);
  }, [spaceId, threadId, streaming, turnStatus, reloadOpenThread]);

  const flushQueue = useCallback(
    async () => {
      const next = queued;
      if (!next) return;
      setQueued(null);
      await send(next, { bypassPending: true });
    },
    [queued, send]
  );

  async function openThread(id: string) {
    if (!spaceId) return;
    userActedRef.current = true;
    setError(null);
    const thread = await fetchChatThread(spaceId, id);
    applyThread(thread);
  }

  function newThread() {
    userActedRef.current = true;
    setThreadId(null);
    threadIdRef.current = null;
    warmRef.current = null;
    if (spaceId) uiPersistence.setChatThreadId(spaceId, null);
    setMessages([]);
    setStack([]);
    setActiveStackId(null);
    setInsight(null);
    setQueued(null);
    setError(null);
    setTurnStatus("idle");
    if (composerFocusedRef.current) warmSession();
  }

  function selectMessage(messageId: string) {
    setInsight({ kind: "reasoning", messageId });
  }

  function selectRead(messageId: string, index: number) {
    setInsight({ kind: "read", messageId, index });
  }

  function closeInsight() {
    setInsight(null);
  }

  function selectStack(id: string) {
    setActiveStackId(id);
    if (spaceId && threadIdRef.current) {
      void setActiveChatStackItem(spaceId, threadIdRef.current, id).catch(() => undefined);
    }
  }

  function reportBatch(result: Awaited<ReturnType<typeof acceptChatBatch>>) {
    if (result.validation_errors?.length) {
      setError(result.validation_errors.join(" "));
      return;
    }
    if (!result.ok && result.failed) {
      const skipped = result.not_applied.map((item) => item.summary || item.kind).join(", ");
      setError(
        `${result.failed.summary || result.failed.kind} failed: ${result.failed.error}${
          skipped ? `. Not applied: ${skipped}` : ""
        }`
      );
    }
  }

  async function continueAfter(result: Awaited<ReturnType<typeof acceptChatBatch>>) {
    const prompt = followUpPrompt(result);
    if (result.created_space_id) {
      if (queued) await flushQueue();
      else openerRef.current = { spaceId: result.created_space_id, prompt };
      onSpaceCreatedRef.current?.(result.created_space_id);
      return;
    }
    onAppliedRef.current?.();
    if (queued) await flushQueue();
    else if (streaming && spaceId) openerRef.current = { spaceId, prompt };
    else await send(prompt, { bypassPending: true, hidden: true });
  }

  function setCredentialSecret(name: string, value: string) {
    secretsRef.current = { ...secretsRef.current, [name]: value };
  }

  const acceptBlocked = useMemo(() => {
    for (const message of messages) {
      if (message.batch?.status !== "pending") continue;
      for (const item of message.batch.items) {
        if (!isChatAuthoringKind(item.kind)) continue;
        try {
          previewChatIntent(item);
        } catch (caught) {
          return caught instanceof Error ? caught.message : "this configuration cannot be opened in the builder";
        }
      }
    }
    return null;
  }, [messages]);

  async function accept() {
    const secrets = secretsRef.current;
    if (!spaceId || !threadIdRef.current) return;
    const pendingBatch = messages.find((message) => message.batch?.status === "pending")?.batch;
    const proposesAnotherSpace = pendingBatch?.items.some((item) => item.kind === "create_space") ?? false;
    if (proposesAnotherSpace) {
      setError("This instance already has its workspace.");
      return;
    }
    setBatchBusy(true);
    setError(null);
    try {
      const authoringItems = (pendingBatch?.items ?? []).filter((item) => isChatAuthoringKind(item.kind));
      if (authoringItems.length) {
        const problems = await preflightChatItems(spaceId, authoringItems);
        if (problems.length) {
          setError(problems.slice(0, 3).join(" "));
          return;
        }
      }
      const settings = await acceptChatBatch(spaceId, threadIdRef.current, {
        phase: "settings",
        credential_secrets: secrets
      });
      if (settings.validation_errors?.length || !settings.ok || settings.finished) {
        await reloadOpenThread();
        reportBatch(settings);
        if (settings.finished) await continueAfter(settings);
        return;
      }
      const authoring = authoringItems.length
        ? await applyChatIntents(spaceId, authoringItems)
        : { ok: true, applied: [], failed: null, not_applied: [] };
      const result = await acceptChatBatch(spaceId, threadIdRef.current, {
        phase: "rest",
        authoring_applied: authoring.applied,
        authoring_failed: authoring.failed
      });
      if (authoring.not_applied.length) {
        const listed = new Set(result.not_applied.map((item) => `${item.kind}:${item.summary}`));
        const missing = authoring.not_applied.filter(
          (item) => !listed.has(`${item.kind}:${item.summary}`)
        );
        result.not_applied = [...missing, ...result.not_applied];
      }
      await reloadOpenThread();
      reportBatch(result);
      if (result.finished !== false) await continueAfter(result);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Failed to apply the change");
    } finally {
      setBatchBusy(false);
    }
  }

  async function confirmPlan(applyReady = false) {
    if (!spaceId || !threadIdRef.current) return;
    setBatchBusy(true);
    setError(null);
    try {
      const plan = [...stack].reverse().find((item) => item.kind === "plan" && item.payload.status !== "confirmed");
      const preview = plan?.payload.preview;
      const previewItems =
        preview && typeof preview === "object" && Array.isArray((preview as { items?: unknown }).items)
          ? (preview as { items: Array<{ kind: string; summary?: string; payload?: Record<string, unknown> }> }).items
          : [];
      if (previewItems.length) {
        const problems = await preflightChatItems(spaceId, previewItems);
        if (problems.length) {
          setError(problems.slice(0, 3).join(" "));
          return;
        }
      }
      const result = await confirmChatPlan(spaceId, threadIdRef.current, applyReady);
      await reloadOpenThread();
      if (!result.ok) {
        setError(result.blocking[0] || "The plan is not ready to confirm.");
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Failed to confirm the plan");
    } finally {
      setBatchBusy(false);
    }
  }

  async function reject() {
    if (!spaceId || !threadIdRef.current) return;
    setBatchBusy(true);
    setError(null);
    try {
      await rejectChatBatch(spaceId, threadIdRef.current);
      await reloadOpenThread();
      await flushQueue();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Failed to reject the change");
    } finally {
      setBatchBusy(false);
    }
  }

  async function recordStackItem(item: {
    kind: ChatStackItem["kind"];
    title: string;
    payload: Record<string, unknown>;
  }) {
    if (!spaceId || !threadIdRef.current) return null;
    const saved = await addChatStackItem(spaceId, threadIdRef.current, item);
    setStack((current) => [...current, saved]);
    setActiveStackId(saved.id);
    return saved;
  }

  async function patchStackItem(itemId: string, payload: Record<string, unknown>) {
    if (!spaceId || !threadIdRef.current) return;
    const saved = await updateChatStackItem(spaceId, threadIdRef.current, itemId, payload);
    setStack((current) => current.map((item) => (item.id === itemId ? saved : item)));
  }

  const insightView = useMemo(
    () => resolveInsight(insight, messages, stack),
    [insight, messages, stack]
  );

  return {
    threads,
    threadId,
    messages,
    stack,
    activeStackId,
    draft,
    setDraft,
    queued,
    setQueued,
    streaming,
    insight,
    insightView,
    closeInsight,
    batchBusy,
    error,
    needsModelSetup,
    markModelReady,
    pending,
    send,
    openThread,
    newThread,
    noteComposerFocus,
    selectStack,
    selectMessage,
    selectRead,
    accept,
    confirmPlan,
    acceptBlocked,
    setCredentialSecret,
    reject,
    recordStackItem,
    patchStackItem
  };
}
