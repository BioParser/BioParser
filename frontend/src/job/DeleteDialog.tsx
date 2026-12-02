import { useEffect, useRef } from "react";
import { DeleteJob } from "./DeleteJob";

export function DeleteDialog({
  jobId,
  displayName,
  onClose,
}: {
  jobId: string;
  displayName: string | null;
  onClose: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    // The menu has handed the focus back to its button by now. Return there afterwards.
    const opener = document.activeElement as HTMLElement | null;
    if (element && !element.open) element.showModal();
    return () => {
      element?.close();
      opener?.focus();
    };
  }, []);
  return (
    <dialog ref={dialog} className="insp-dialog" aria-label="Delete job" onCancel={onClose}>
      <DeleteJob jobId={jobId} displayName={displayName} confirmOnly onCancel={onClose} />
    </dialog>
  );
}
