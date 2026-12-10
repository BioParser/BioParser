import { useEffect, useRef } from "react";

/** Runs ``flush`` on ``pagehide`` while ``enabled`` (e.g. unsaved edit mode). */
export function usePageHideFlush(enabled: boolean, flush: () => void): void {
  const flushRef = useRef(flush);
  flushRef.current = flush;
  useEffect(() => {
    if (!enabled) {
      return undefined;
    }
    function onPageHide() {
      flushRef.current();
    }
    window.addEventListener("pagehide", onPageHide);
    return () => {
      window.removeEventListener("pagehide", onPageHide);
    };
  }, [enabled]);
}
