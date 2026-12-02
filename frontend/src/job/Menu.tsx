import { type KeyboardEvent, type ReactNode, useEffect, useId, useRef, useState } from "react";

export function Caret() {
  return (
    <svg className="results-expand-icon" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M4 6.25 8 10.25l4-4" />
    </svg>
  );
}

// A button that opens a short list. Arrow keys move through it. Escape closes it and gives the
// focus back to the button.
export function Menu({
  label,
  icon,
  caret = false,
  disabled = false,
  children,
}: {
  label: string;
  icon?: ReactNode;
  caret?: boolean;
  disabled?: boolean;
  children: (close: () => void) => ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    function away(event: MouseEvent) {
      if (root.current && !root.current.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("mousedown", away);
    list.current?.querySelector<HTMLElement>("[role=menuitem]:not(:disabled)")?.focus();
    return () => document.removeEventListener("mousedown", away);
  }, [open]);

  function close() {
    setOpen(false);
    button.current?.focus();
  }
  function key(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape") {
      event.preventDefault();
      close();
      return;
    }
    if (event.key === "Tab") {
      setOpen(false);
      return;
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const items = [
      ...(list.current?.querySelectorAll<HTMLElement>("[role=menuitem]:not(:disabled)") ?? []),
    ];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = event.key === "ArrowDown" ? at + 1 : at - 1;
    items[(next + items.length) % items.length]?.focus();
  }

  return (
    <div className="insp-menu" ref={root}>
      <button
        type="button"
        ref={button}
        className={caret ? "insp-menu-button" : "insp-menu-button insp-menu-icon"}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={caret ? undefined : label}
        disabled={disabled}
        onClick={() => setOpen(!open)}
      >
        {icon}
        {caret && label}
        {caret && <Caret />}
      </button>
      {open && (
        <div
          id={id}
          ref={list}
          role="menu"
          aria-label={label}
          className="insp-menu-list"
          onKeyDown={key}
        >
          {children(close)}
        </div>
      )}
    </div>
  );
}
