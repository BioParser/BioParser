import type { JobStatusFullResponse } from "../api/client";
import { ApiError } from "../api/client";
import { inspectorAccess } from "../job/access";
import { EvidenceDetails } from "./details/EvidenceDetails";
import { artifactError } from "./messages";
import type { resolveObservation } from "./observation";
import type { indexBlocks } from "./parserBlocks";

export function EvidencePanel({
  job,
  observationCount,
  extractionState,
  observationIndex,
  resolved,
  blocks,
  page,
  onJump,
  active,
  onActive,
  tableHandEdited = false,
}: {
  job: JobStatusFullResponse | undefined;
  observationCount: number;
  extractionState: { isPending: boolean; isError: boolean; error: Error | null };
  observationIndex: number | null;
  resolved: ReturnType<typeof resolveObservation> | null;
  blocks: ReturnType<typeof indexBlocks> | null;
  page: number;
  onJump: (page: number) => void;
  active: string | null;
  // `toggle` is true only for the colored legend chips.
  onActive: (field: string, toggle?: boolean) => void;
  /** The results table row has hand-edited cells; evidence still shows extraction. */
  tableHandEdited?: boolean;
}) {
  if (inspectorAccess(job) !== "full") {
    return (
      <div className="insp-waiting" role="status">
        <p>
          <b>No observations yet.</b>
        </p>
        <p>
          The job is {job?.status ?? "not finished"}. Observations appear here when extraction
          finishes. The Parse tab works now.
        </p>
      </div>
    );
  }
  if (extractionState.isPending) {
    return <p role="status">Loading the observations…</p>;
  }
  if (extractionState.isError) {
    const waiting =
      extractionState.error instanceof ApiError && extractionState.error.status === 409;
    return waiting ? (
      <div className="insp-waiting" role="status">
        <p>
          <b>No observations yet.</b>
        </p>
        <p>
          The job is {job?.status ?? "not finished"}. Observations appear here when extraction
          finishes. The Parse tab works now.
        </p>
      </div>
    ) : (
      <p role="alert" className="evidence-error">
        {artifactError(extractionState.error as Error, "extraction")}
      </p>
    );
  }
  if (observationCount === 0) {
    return (
      <p className="insp-waiting">
        <b>No observations were found in this document.</b> The Parse tab shows what the parser saw,
        which is the place to look when something should have been found.
      </p>
    );
  }
  if (observationIndex === null) {
    return (
      <p className="insp-waiting">
        Select an observation in the table to see where it came from. {observationCount}{" "}
        {observationCount === 1 ? "observation was" : "observations were"} found.
      </p>
    );
  }
  if (resolved === null || blocks === null) {
    return (
      <p role="alert" className="evidence-error">
        This job has no observation {observationIndex + 1}. It has {observationCount}.
      </p>
    );
  }
  return (
    <>
      {tableHandEdited && (
        <p className="insp-hand-edit-notice" role="note">
          Some values in the results table were edited by hand. The evidence below is still the
          extracted text.
        </p>
      )}
      <EvidenceDetails
        fields={resolved.fields}
        targets={resolved.targets}
        blocks={blocks}
        page={page}
        onJump={onJump}
        active={active}
        onActive={onActive}
      />
    </>
  );
}
