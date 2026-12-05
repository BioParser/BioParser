import { type RefObject, useEffect, useState } from "react";

export function PageField({
  page,
  pageCount,
  onPage,
}: {
  page: number;
  pageCount: number;
  onPage: (page: number) => void;
}) {
  const [text, setText] = useState(String(page));
  // A new page replaces a half typed number. Typing itself does not.
  const [fromPage, setFromPage] = useState(page);
  if (page !== fromPage) {
    setFromPage(page);
    setText(String(page));
  }
  function commit() {
    const next = Number(text);
    if (Number.isInteger(next) && next >= 1 && next <= pageCount) {
      onPage(next);
    } else {
      setText(String(page));
    }
  }
  return (
    <span className="insp-page-field">
      <input
        type="text"
        inputMode="numeric"
        aria-label="Page number"
        value={text}
        size={3}
        onChange={(event) => setText(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter") {
            commit();
          }
        }}
      />
      <span aria-hidden="true"> / {pageCount}</span>
      <span className="visually-hidden"> of {pageCount}</span>
    </span>
  );
}

export function useElementSize(ref: RefObject<HTMLElement | null>) {
  const [size, setSize] = useState({ width: 0, height: 0 });
  useEffect(() => {
    const element = ref.current;
    if (element === null) {
      return;
    }
    const observer = new ResizeObserver(([entry]) => {
      if (entry !== undefined) {
        setSize({
          width: Math.round(entry.contentRect.width),
          height: Math.round(entry.contentRect.height),
        });
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [ref]);
  return size;
}

export function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}
