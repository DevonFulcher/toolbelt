// Keeps the page scrolled to the end of a transcript that grows, but only
// while the reader is at the end: otherwise it reports that there is more.
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { isNearBottom } from "../../logic/runChat/entries";

const scroller = (): HTMLElement => (document.scrollingElement as HTMLElement | null) ?? document.documentElement;
const atBottom = (): boolean => isNearBottom(scroller());

/**
 * `signature` changes whenever the end of the transcript does (a new entry, a
 * result filled in). `prependKey` changes when entries are added at the top:
 * the scroll position is then kept on what the reader was looking at.
 */
export function useStickToBottom(signature: string, prependKey: string) {
  const stuck = useRef(true);
  const [unseen, setUnseen] = useState(false);
  const previous = useRef(signature);
  const anchor = useRef<{ height: number; top: number } | null>(null);

  useEffect(() => {
    const onScroll = (): void => {
      stuck.current = atBottom();
      if (stuck.current) setUnseen(false);
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useLayoutEffect(() => {
    const grew = signature !== previous.current;
    previous.current = signature;
    if (stuck.current) scroller().scrollTop = scroller().scrollHeight;
    else if (grew) setUnseen(true);
  }, [signature]);

  useLayoutEffect(() => {
    const saved = anchor.current;
    if (saved === null) return;
    anchor.current = null;
    const el = scroller();
    el.scrollTop = saved.top + (el.scrollHeight - saved.height);
  }, [prependKey]);

  /** Call before earlier entries are added. */
  const keepPosition = useCallback((): void => {
    const el = scroller();
    anchor.current = { height: el.scrollHeight, top: el.scrollTop };
    stuck.current = false;
  }, []);
  /** Scroll to the end now, and follow from there (the reader sent a message, or asked for the new ones). */
  const toBottom = useCallback((): void => {
    stuck.current = true;
    setUnseen(false);
    scroller().scrollTop = scroller().scrollHeight;
  }, []);
  return { unseen, keepPosition, toBottom };
}
