import { useEffect, useRef } from "react";

/**
 * Runs ``flush`` on ``pagehide`` while ``enabled`` (e.g. unsaved edit mode).
 * Optionally warns via ``beforeunload`` when ``shouldWarnBeforeUnload`` returns true
 * (e.g. when pending edits exceed browser ``fetch(..., { keepalive: true })`` payload limits).
 */
export function usePageHideFlush(
  enabled: boolean,
  flush: () => void,
  shouldWarnBeforeUnload?: () => boolean,
): void {
  const flushRef = useRef(flush);
  flushRef.current = flush;
  const warnRef = useRef(shouldWarnBeforeUnload);
  warnRef.current = shouldWarnBeforeUnload;
  useEffect(() => {
    if (!enabled) {
      return undefined;
    }
    function onPageHide() {
      flushRef.current();
    }
    function onBeforeUnload(event: BeforeUnloadEvent) {
      if (warnRef.current?.()) {
        event.preventDefault();
        event.returnValue = "";
      }
    }
    window.addEventListener("pagehide", onPageHide);
    window.addEventListener("beforeunload", onBeforeUnload);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
      window.removeEventListener("beforeunload", onBeforeUnload);
    };
  }, [enabled]);
}
