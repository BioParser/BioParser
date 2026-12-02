import { type KeyboardEvent, type PointerEvent, useRef } from "react";

const DETAIL_SPLIT_DEFAULT = 0.5;

export function DetailSplit({
  value,
  onChange,
}: {
  value: number;
  onChange: (value: number) => void;
}) {
  const dragging = useRef(false);
  const clamp = (next: number) => Math.min(0.85, Math.max(0.2, next));
  function move(event: PointerEvent<HTMLDivElement>) {
    const container = event.currentTarget.parentElement;
    if (!dragging.current || container === null) {
      return;
    }
    const rect = container.getBoundingClientRect();
    onChange(clamp((event.clientY - rect.top) / rect.height));
  }
  function key(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 0.1 : 0.02;
    if (event.key === "ArrowUp") onChange(clamp(value - step));
    else if (event.key === "ArrowDown") onChange(clamp(value + step));
    else if (event.key === "Home") onChange(0.2);
    else if (event.key === "End") onChange(0.85);
    else return;
    event.preventDefault();
  }
  return (
    // biome-ignore lint/a11y/useSemanticElements: a window splitter is a separator that takes focus
    <div
      role="separator"
      tabIndex={0}
      aria-orientation="horizontal"
      aria-label="Resize the PDF and the details"
      aria-valuemin={20}
      aria-valuemax={85}
      aria-valuenow={Math.round(value * 100)}
      className="insp-handle-row"
      onPointerDown={(event) => {
        dragging.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={move}
      onPointerUp={() => {
        dragging.current = false;
      }}
      onKeyDown={key}
      onDoubleClick={() => onChange(DETAIL_SPLIT_DEFAULT)}
    />
  );
}
