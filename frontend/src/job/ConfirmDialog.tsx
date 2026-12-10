import { type ReactNode, useLayoutEffect, useRef } from "react";

// A job question in a modal. The safe button takes focus. Closing returns focus to the
// control that opened it. A closed dialog will not take the focus.
export function ConfirmDialog({
  label,
  question,
  error,
  confirmLabel,
  pendingLabel,
  onConfirm,
  pending,
  dismissLabel,
  onDismiss,
  onClose,
}: {
  label: string;
  question: ReactNode;
  error: string | null;
  confirmLabel: string;
  pendingLabel: string;
  onConfirm: () => void;
  pending: boolean;
  dismissLabel: string;
  onDismiss: () => void;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const dismiss = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const element = dialog.current;
    const opener = document.activeElement as HTMLElement | null;
    if (element && !element.open) element.showModal();
    dismiss.current?.focus();
    return () => {
      element?.close();
      opener?.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className="insp-dialog" aria-label={label} onCancel={onClose}>
      <div className="job-confirm">
        <p id="job-confirm-question">{question}</p>
        {error !== null && <p role="alert">{error}</p>}
        <p className="job-confirm-actions">
          <button
            type="button"
            className="button-danger"
            aria-describedby="job-confirm-question"
            disabled={pending}
            onClick={onConfirm}
          >
            {pending ? pendingLabel : confirmLabel}
          </button>
          <button
            type="button"
            ref={dismiss}
            aria-describedby="job-confirm-question"
            disabled={pending}
            onClick={onDismiss}
          >
            {dismissLabel}
          </button>
        </p>
      </div>
    </dialog>
  );
}
