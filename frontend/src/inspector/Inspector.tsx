import { useQuery } from "@tanstack/react-query";
import {
  type CSSProperties,
  type ReactNode,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import type { Observation } from "../api/client";
import {
  ApiError,
  getExtractionArtifact,
  getParserArtifact,
  type JobStatusFullResponse,
} from "../api/client";
import { artifactQueryKey } from "../api/keys";
import { retryArtifact } from "../api/queryClient";
import { inspectorAccess } from "../job/access";
import { usePdfDocument } from "../pdf/usePdfDocument";
import { ParseDetails } from "./details/ParseDetails";
import { EvidencePanel } from "./EvidencePanel";
import { artifactError, documentError } from "./messages";
import { indexBlocks, resolveObservation, type Target } from "./model";
import {
  DEFAULT_TOGGLES,
  EvidenceOverlay,
  ParseOverlay,
  type ParseToggles,
  type Pick,
} from "./Overlays";
import { ParseToggleBar } from "./ParseToggleBar";
import { PdfViewer } from "./PdfViewer";
import { SplitHandle } from "./SplitHandle";

// The inspector pane: the PDF with its overlays, and the details under it.
// Parse mode needs only the parser artifact, so it works while the job is still extracting.
// Evidence mode adds the extraction artifact and one selected observation.

export type Mode = "parse" | "evidence";

// Order and Roles start on. Glyph boxes and table cells start off.
const TOGGLES_KEY = "inspector.layers";
const DETAIL_SPLIT_KEY = "inspector.detail-split";
const DETAIL_SPLIT_MIN = 0.2;
const DETAIL_SPLIT_MAX = 0.85;
const DETAIL_SPLIT_DEFAULT = 0.5;

// An ETS column whose own evidence may be absent, and the printed field that grounds it.
// Class and the measurement bounds are renamed in resolveObservation, so they are not here.
const FIELD_FALLBACK: Record<string, string> = {
  scientificName: "verbatimScientificName",
  traitValue: "verbatimTraitValue",
  traitUnit: "verbatimTraitUnit",
};

// The citation for a field, or for the printed field that grounds an ETS column.
function locate(resolved: { targets: Target[] } | null, field: string): Target | undefined {
  if (resolved == null) {
    return undefined;
  }
  const names = [field, FIELD_FALLBACK[field]].filter((name): name is string => name !== undefined);
  const matches = names.flatMap((name) => resolved.targets.filter((item) => item.field === name));
  return matches.find((item) => item.boxes.length > 0) ?? matches[0];
}

function loadToggles(): ParseToggles {
  try {
    const saved = localStorage.getItem(TOGGLES_KEY);
    return saved ? { ...DEFAULT_TOGGLES, ...JSON.parse(saved) } : DEFAULT_TOGGLES;
  } catch {
    return DEFAULT_TOGGLES;
  }
}

type InspectorProps = {
  jobId: string;
  job: JobStatusFullResponse | undefined;
  mode: Mode;
  onMode: (mode: Mode) => void;
  observationIndex: number | null;
  page: number | null;
  onPage: (page: number) => void;
  // False until the traits are extracted: Parse works on the parsed pages alone.
  evidenceReady?: boolean;
  onCollapse: () => void;
  // A field chosen from the results list. `tick` changes on every click, so the same field
  // moves the view again.
  focusField?: { field: string; tick: number } | null;
};

export function Inspector({
  jobId,
  job,
  mode,
  onMode,
  observationIndex,
  page,
  onPage,
  evidenceReady = true,
  onCollapse,
  focusField,
}: InspectorProps) {
  // Ask only once the job has reached the stage that stores the artifact. A 409 is not
  // retried, so a query started too early would stay empty after the job moved on.
  const access = inspectorAccess(job);
  const parser = useQuery({
    queryKey: artifactQueryKey("parser", jobId),
    queryFn: ({ signal }) => getParserArtifact(jobId, signal),
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryArtifact,
    enabled: access !== "none",
  });
  const extraction = useQuery({
    queryKey: artifactQueryKey("extraction", jobId),
    queryFn: ({ signal }) => getExtractionArtifact(jobId, signal),
    staleTime: Number.POSITIVE_INFINITY,
    retry: retryArtifact,
    enabled: access === "full",
  });
  const pdf = usePdfDocument(jobId, parser.isSuccess);

  const [toggles, setToggles] = useState(loadToggles);
  useEffect(() => localStorage.setItem(TOGGLES_KEY, JSON.stringify(toggles)), [toggles]);
  const [viewShare, setViewShare] = useState(() => {
    const saved = Number(localStorage.getItem(DETAIL_SPLIT_KEY));
    return saved >= DETAIL_SPLIT_MIN && saved <= DETAIL_SPLIT_MAX ? saved : DETAIL_SPLIT_DEFAULT;
  });
  useEffect(() => localStorage.setItem(DETAIL_SPLIT_KEY, String(viewShare)), [viewShare]);
  const [picked, setPicked] = useState<Pick | null>(null);
  // The field picked in the legend, the text, or on the page.
  const [activeField, setActiveField] = useState<string | null>(null);
  // What the view should move to. Clearing a field does not change it, so the page stays put.
  const [scroll, setScroll] = useState<{ field: string; key: string; page?: number } | null>(null);

  const artifact = parser.data;
  const blocks = useMemo(() => (artifact ? indexBlocks(artifact) : null), [artifact]);
  const observations = extraction.data?.observations ?? [];
  const observation =
    observationIndex === null
      ? undefined
      : (observations[observationIndex] as Observation | undefined);
  const resolved = useMemo(
    () => (observation && blocks ? resolveObservation(observation, blocks) : null),
    [observation, blocks],
  );

  // The page of the value, unless the reader moved to another page.
  const evidencePage =
    mode === "evidence" && resolved
      ? (
          resolved.targets.find((target) => target.field === "verbatimTraitValue") ??
          resolved.targets[0]
        )?.pageNumber
      : undefined;
  const pageCount = artifact?.pages.length ?? 0;
  // Prefer the URL page, then the observation's page. Keep the last shown page instead of
  // falling back to 1, so opening evidence does not flash the title page.
  const lastShown = useRef(1);
  const shown = Math.min(
    Math.max(page ?? evidencePage ?? lastShown.current, 1),
    Math.max(pageCount, 1),
  );
  lastShown.current = shown;
  const pageData = artifact?.pages.find((item) => item.page_number === shown);
  const shownRef = useRef(shown);
  shownRef.current = shown;
  const onPageRef = useRef(onPage);
  onPageRef.current = onPage;

  // A new row keeps the pressed pill and follows it. A results-list click selects that field.
  // With nothing pressed, the view goes to the value. Remembering the row and the click keeps
  // a later page change from running this again.
  const [seen, setSeen] = useState<{ row: number | null; tick: number | null }>({
    row: null,
    tick: null,
  });
  if (resolved != null && observationIndex != null) {
    const click = focusField != null && seen.tick !== focusField.tick ? focusField : null;
    const rowChanged = seen.row !== observationIndex;
    if (click != null) {
      const target = locate(resolved, click.field);
      if (target !== undefined) {
        setSeen({ row: observationIndex, tick: click.tick });
        setActiveField(target.field);
        setScroll({ field: target.field, key: `click-${click.tick}`, page: target.pageNumber });
      }
    } else if (rowChanged) {
      const field = activeField ?? "verbatimTraitValue";
      const target = locate(resolved, field);
      setSeen({ row: observationIndex, tick: seen.tick });
      setScroll({
        field: target?.field ?? field,
        key: `open-${jobId}-${observationIndex}:${field}`,
        page: target?.pageNumber,
      });
    }
  }

  // The page lives in the URL. This writes it when a move asked for a different page.
  useLayoutEffect(() => {
    if (scroll?.page != null && scroll.page !== shownRef.current) {
      onPageRef.current(scroll.page);
    }
  }, [scroll]);

  // Move the view to a field. `select` presses its pill. A fresh key scrolls even when the
  // field was already the one on screen.
  function showField(field: string, select: boolean) {
    const target = locate(resolved, field);
    const placed = target?.field ?? field;
    if (select) {
      setActiveField(placed);
    }
    setScroll({
      field: placed,
      key: `${jobId}-${observationIndex}:${placed}:${Date.now()}`,
      page: target?.pageNumber,
    });
  }

  // A box or a mark only selects. A legend pill toggles, and turning one on moves the view.
  function activate(field: string, move = false, toggle = false) {
    if (toggle && field === activeField) {
      setActiveField(null);
      return;
    }
    if (move) {
      showField(field, true);
      return;
    }
    setActiveField(locate(resolved, field)?.field ?? field);
  }

  const focusTarget =
    mode === "evidence" && resolved && scroll
      ? resolved.targets.find(
          (target) =>
            target.field === scroll.field && target.pageNumber === shown && target.boxes.length > 0,
        )
      : undefined;
  // All the boxes of the target at once, so a citation over several lines is centered as a whole.
  const focus =
    focusTarget !== undefined && focusTarget.boxes.length > 0
      ? {
          box: {
            x0: Math.min(...focusTarget.boxes.map((box) => box.x0)),
            y0: Math.min(...focusTarget.boxes.map((box) => box.y0)),
            x1: Math.max(...focusTarget.boxes.map((box) => box.x1)),
            y1: Math.max(...focusTarget.boxes.map((box) => box.y1)),
          },
          key: scroll?.key ?? "",
        }
      : null;

  let body: ReactNode;
  const notParsed = (
    <div className="insp-waiting" role="status">
      <p>
        <b>This PDF is not parsed yet.</b>
      </p>
      <p>
        The job is {job?.status ?? "not started"}. Open the inspector once the parser has stored its
        result. Parse works while traits are still being extracted.
      </p>
    </div>
  );
  if (access === "none") {
    body = notParsed;
  } else if (parser.isPending) {
    body = <p role="status">Loading the parsed document…</p>;
  } else if (parser.isError) {
    const waiting = parser.error instanceof ApiError && parser.error.status === 409;
    body = waiting ? (
      notParsed
    ) : (
      <p role="alert" className="evidence-error">
        {artifactError(parser.error, "parser")}
      </p>
    );
  } else if (
    pdf.pdf.data === undefined &&
    (pdf.pdf.error !== null || pdf.checksum.error !== null)
  ) {
    body = (
      <p role="alert" className="evidence-error">
        {documentError((pdf.pdf.error ?? pdf.checksum.error) as Error, pdf.checksum.error !== null)}
      </p>
    );
  } else if (pdf.pdf.data === undefined || pageData === undefined || artifact === undefined) {
    body = <p role="status">Loading the PDF…</p>;
  } else {
    const toolbar =
      mode === "parse" ? <ParseToggleBar toggles={toggles} onChange={setToggles} /> : undefined;
    body = (
      <div className="insp-split" style={{ "--insp-view": viewShare } as CSSProperties}>
        <PdfViewer
          pdf={pdf.pdf.data}
          page={shown}
          onPage={onPage}
          focus={focus}
          toolbar={toolbar}
          onClear={mode === "evidence" ? () => setActiveField(null) : () => setPicked(null)}
        >
          {mode === "parse" ? (
            <ParseOverlay page={pageData} toggles={toggles} selected={picked} onPick={setPicked} />
          ) : resolved ? (
            <EvidenceOverlay
              targets={resolved.targets}
              page={shown}
              active={activeField}
              onActive={activate}
            />
          ) : null}
        </PdfViewer>
        <SplitHandle
          value={viewShare}
          onChange={setViewShare}
          orientation="horizontal"
          min={DETAIL_SPLIT_MIN}
          max={DETAIL_SPLIT_MAX}
          reset={DETAIL_SPLIT_DEFAULT}
          label="Resize the PDF and the details"
          className="insp-handle-row"
        />
        <div className="insp-details">
          {mode === "parse" ? (
            <ParseDetails
              artifact={artifact}
              page={pageData}
              selected={picked}
              onPick={setPicked}
            />
          ) : (
            <EvidencePanel
              job={job}
              observationCount={observations.length}
              extractionState={extraction}
              observationIndex={observationIndex}
              resolved={resolved}
              blocks={blocks}
              page={shown}
              onJump={onPage}
              active={activeField}
              onActive={(field, toggle) => activate(field, true, toggle)}
            />
          )}
        </div>
      </div>
    );
  }

  return (
    <section className="insp" aria-label="Inspector">
      <div className="insp-header">
        <div role="tablist" aria-label="Inspector mode" className="insp-tabs">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "evidence"}
            disabled={!evidenceReady}
            title={evidenceReady ? undefined : "Available once the traits have been extracted"}
            onClick={() => onMode("evidence")}
          >
            Evidence
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "parse"}
            onClick={() => onMode("parse")}
          >
            Parse
          </button>
        </div>
        <button
          type="button"
          className="insp-close"
          aria-label="Close inspector"
          title="Close inspector"
          onClick={onCollapse}
        >
          <svg viewBox="0 0 16 16" aria-hidden="true">
            <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" />
          </svg>
        </button>
      </div>
      <div className="insp-body">{body}</div>
    </section>
  );
}
