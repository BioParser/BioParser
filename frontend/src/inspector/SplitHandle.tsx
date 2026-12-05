import { type KeyboardEvent, type PointerEvent, useRef } from "react";

// A focusable splitter. Vertical is a bar dragged sideways. Horizontal is a bar dragged up and down.
export function SplitHandle({
  value,
  onChange,
  orientation,
  min,
  max,
  label,
  className,
  reset,
}: {
  value: number;
  onChange: (value: number) => void;
  orientation: "vertical" | "horizontal";
  min: number;
  max: number;
  label: string;
  className: string;
  reset: number;
}) {
  const dragging = useRef(false);
  const clamp = (next: number) => Math.min(max, Math.max(min, next));
  function move(event: PointerEvent<HTMLDivElement>) {
    const container = event.currentTarget.parentElement;
    if (!dragging.current || container === null) {
      return;
    }
    const rect = container.getBoundingClientRect();
    const fraction =
      orientation === "vertical"
        ? (event.clientX - rect.left) / rect.width
        : (event.clientY - rect.top) / rect.height;
    onChange(clamp(fraction));
  }
  function key(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 0.1 : 0.02;
    const decrease = orientation === "vertical" ? "ArrowLeft" : "ArrowUp";
    const increase = orientation === "vertical" ? "ArrowRight" : "ArrowDown";
    if (event.key === decrease) onChange(clamp(value - step));
    else if (event.key === increase) onChange(clamp(value + step));
    else if (event.key === "Home") onChange(min);
    else if (event.key === "End") onChange(max);
    else return;
    event.preventDefault();
  }
  return (
    // biome-ignore lint/a11y/useSemanticElements: a window splitter is a separator that takes focus
    <div
      role="separator"
      tabIndex={0}
      aria-orientation={orientation}
      aria-label={label}
      aria-valuemin={Math.round(min * 100)}
      aria-valuemax={Math.round(max * 100)}
      aria-valuenow={Math.round(value * 100)}
      className={className}
      onPointerDown={(event) => {
        dragging.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={move}
      onPointerUp={() => {
        dragging.current = false;
      }}
      onKeyDown={key}
      onDoubleClick={() => onChange(reset)}
    />
  );
}
