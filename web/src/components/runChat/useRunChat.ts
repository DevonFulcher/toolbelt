// A run's chat: its page fetched once, then kept current by the live stream;
// sending a message and loading earlier entries.
import { useCallback, useEffect, useRef, useState } from "react";
import { fetchRunChat, sendRunMessage } from "../../api/client";
import { useApp, useAppStore } from "../../store/StoreContext";

let localCounter = 0;

export function useRunChat(runId: string, fetchImpl: typeof fetch = fetch) {
  const store = useAppStore();
  const chat = useApp((s) => s.runChats[runId]);
  const connection = useApp((s) => s.connection);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const loaded = chat !== undefined;

  useEffect(() => {
    if (loaded) return;
    let current = true;
    fetchRunChat(runId, {}, fetchImpl)
      .then((page) => {
        if (current) store.getState().runChatLoaded(runId, page);
      })
      .catch((failure: unknown) => {
        if (current) setLoadError(failure instanceof Error ? failure.message : String(failure));
      });
    return () => {
      current = false;
    };
  }, [runId, loaded, fetchImpl, store]);

  // Events missed while the stream was down: when it is back, read the tail again.
  const wasLive = useRef(connection === "live");
  useEffect(() => {
    const back = connection === "live" && !wasLive.current;
    wasLive.current = connection === "live";
    if (!back || !loaded) return;
    fetchRunChat(runId, {}, fetchImpl)
      .then((page) => store.getState().runChatLoaded(runId, page))
      .catch(() => undefined);
  }, [connection, loaded, runId, fetchImpl, store]);

  // Entries an event skipped, or a run that just ended: read the tail again.
  const stale = chat?.stale ?? false;
  useEffect(() => {
    if (!stale) return;
    fetchRunChat(runId, {}, fetchImpl)
      .then((page) => store.getState().runChatLoaded(runId, page))
      .catch(() => undefined);
  }, [stale, runId, fetchImpl, store]);

  const firstIndex = chat?.entries[0]?.index;
  const loadEarlier = useCallback(async (): Promise<void> => {
    if (firstIndex === undefined) return;
    setLoadingEarlier(true);
    try {
      store.getState().runChatLoaded(runId, await fetchRunChat(runId, { before: firstIndex }, fetchImpl), true);
    } catch (failure) {
      setLoadError(failure instanceof Error ? failure.message : String(failure));
    } finally {
      setLoadingEarlier(false);
    }
  }, [firstIndex, runId, fetchImpl, store]);

  const send = useCallback(
    async (text: string): Promise<void> => {
      const localId = `local-${(localCounter += 1)}`;
      const state = store.getState();
      state.runSendStarted(runId, { localId, text, status: "posting" });
      try {
        await sendRunMessage(runId, text, fetchImpl);
        store.getState().runSendStatus(runId, localId, "queued");
      } catch (failure) {
        store.getState().runSendFailed(runId, localId, failure instanceof Error ? failure.message : String(failure));
      }
    },
    [runId, fetchImpl, store],
  );

  return { chat, loadError, loadingEarlier, loadEarlier, send };
}
