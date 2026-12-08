const iconClass = "results-expand-icon results-row-action-icon";

export function PenIcon({ className = iconClass }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 16 16" aria-hidden="true">
      <path d="M10.5 2.5 13 5 5.5 12.5 2.5 13.5 3.5 10.5Z" />
      <path d="M9 4 12 7" />
    </svg>
  );
}

/** Classic undo arrow: left-pointing head with a curve returning to the right. */
export function RevertIcon({ className = iconClass }: { className?: string }) {
  return (
    <svg className={className} viewBox="0 0 16 16" aria-hidden="true">
      <path d="M6 3.5 3 6.5 6 9.5" />
      <path d="M3 6.5h7a3.25 3.25 0 0 1 0 6.5H7.5" />
    </svg>
  );
}

