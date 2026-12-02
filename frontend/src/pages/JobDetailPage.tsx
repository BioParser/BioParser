import { useQuery } from "@tanstack/react-query";
import {
  type KeyboardEvent,
  type PointerEvent,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useParams, useSearchParams } from "react-router";
import { ApiError, getJob } from "../api/client";
import { Inspector, type Mode } from "../inspector/Inspector";
import { inspectorAccess } from "../job/access";
import { JobBar } from "../job/JobBar";
import { jobQueryKey } from "../job/query";
import { isFinished } from "../jobStatus";
import { JobResults } from "../results/JobResults";

const SPLIT_KEY = "inspector.split";
const SPLIT_DEFAULT = 0.5;
const WIDE_QUERY = "(min-width: 60rem)";
// Wide enough for Download, Inspector and More actions on one row, with the card padding.
const LEFT_MIN_REM = 24;
const RIGHT_MIN_REM = 24;
const GUTTER_REM = 0.75;

function isPermanentError(error: Error | null): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

function parseIndex(value: string | null): number | null {
  return value !== null && /^\d+$/.test(value) ? Number(value) : null;
}

function parsePane(value: string | null): Mode | null {
  return value === "parse" || value === "evidence" ? value : null;
}

// Pixel tracks that always fill the row. A fr maximum below the inspector's minimum
// leaves empty space after the inspector once the drag hits that minimum.
function paneColumns(width: number, split: number, rootPx: number): string {
  const gutter = GUTTER_REM * rootPx;
  const leftMin = LEFT_MIN_REM * rootPx;
  const rightMin = RIGHT_MIN_REM * rootPx;
  const available = width - gutter;
  if (width <= 0 || available <= 0) {
    return `minmax(${LEFT_MIN_REM}rem, ${split}fr) ${GUTTER_REM}rem minmax(${RIGHT_MIN_REM}rem, ${1 - split}fr)`;
  }
  let left = split * width - gutter / 2;
  const maxLeft = Math.max(leftMin, available - rightMin);
  left = Math.min(Math.max(left, leftMin), maxLeft);
  return `${left}px ${gutter}px ${available - left}px`;
}

function subscribeWide(callback: () => void) {
  const query = window.matchMedia(WIDE_QUERY);
  query.addEventListener("change", callback);
  return () => query.removeEventListener("change", callback);
}

function useWide(): boolean {
  return useSyncExternalStore(subscribeWide, () => window.matchMedia(WIDE_QUERY).matches);
}

export function JobDetailPage() {
  const { jobId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const wide = useWide();
  const observationIndex = parseIndex(params.get("observation"));
  const page = parseIndex(params.get("page"));
  const pane = parsePane(params.get("pane"));
  const inspectOpen = params.has("inspect");

  const update = useCallback(
    (changes: Record<string, string | null>, replace = false) => {
      setParams(
        (previous) => {
          const next = new URLSearchParams(previous);
          for (const [key, value] of Object.entries(changes)) {
            if (value === null) next.delete(key);
            else next.set(key, value);
          }
          return next;
        },
        { replace },
      );
    },
    [setParams],
  );

  const [visible, setVisible] = useState(document.visibilityState !== "hidden");
  useEffect(() => {
    const onVisibility = () => setVisible(document.visibilityState !== "hidden");
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);

  const job = useQuery({
    // detail=full: the page shows the stored record, and usePdfDocument reads the document
    // checksum from the same cache entry.
    queryKey: jobQueryKey(jobId),
    queryFn: ({ signal }) => getJob(jobId, signal, "full"),
    enabled: visible,
    // Polling is also the retry schedule, so transient failures remain visible.
    retry: false,
    refetchOnWindowFocus: false,
    refetchInterval: (query) => {
      if (!visible || isPermanentError(query.state.error)) return false;
      const status = query.state.data?.status;
      return status !== undefined && isFinished(status) ? false : 3000;
    },
  });
  const missing = job.error instanceof ApiError && [404, 422].includes(job.error.status);

  const access = inspectorAccess(job.data);
  const evidenceReady = access === "full";
  // inspect on/off and pane (parse|evidence) are separate. Missing inspect means closed.
  const open = inspectOpen && access !== "none";
  const mode: Mode = pane === "evidence" && evidenceReady ? "evidence" : "parse";

  const [split, setSplit] = useState(() => {
    const saved = Number(localStorage.getItem(SPLIT_KEY));
    return saved >= 0.25 && saved <= 0.75 ? saved : SPLIT_DEFAULT;
  });
  useEffect(() => localStorage.setItem(SPLIT_KEY, String(split)), [split]);
  const gridRef = useRef<HTMLDivElement>(null);
  const [track, setTrack] = useState({ width: 0, root: 16 });
  useLayoutEffect(() => {
    const grid = gridRef.current;
    if (!grid || !wide || !open) {
      return;
    }
    // The tracks are written onto the grid, so its own width follows those tracks and never
    // shrinks with the window. The row around it does, and that is the space the panes share.
    const space = grid.parentElement ?? grid;
    const measure = () => {
      const next = {
        width: space.clientWidth,
        root: Number.parseFloat(getComputedStyle(document.documentElement).fontSize) || 16,
      };
      setTrack((prev) => (prev.width === next.width && prev.root === next.root ? prev : next));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(space);
    return () => observer.disconnect();
  }, [wide, open]);

  // Open and wide: the grid fills the screen below the header, and each pane scrolls inside
  // itself, so the page does not scroll. The height comes from where the grid starts.
  const fixed = wide && open;
  useLayoutEffect(() => {
    const grid = gridRef.current;
    if (!fixed || !grid) {
      return;
    }
    function fitHeight() {
      if (grid) {
        const main = grid.closest("main");
        const below = main ? Number.parseFloat(getComputedStyle(main).paddingBottom) : 0;
        grid.style.setProperty(
          "--insp-h",
          `${Math.max(400, window.innerHeight - grid.getBoundingClientRect().top - below)}px`,
        );
      }
    }
    window.scrollTo(0, 0);
    fitHeight();
    window.addEventListener("resize", fitHeight);
    return () => window.removeEventListener("resize", fitHeight);
  }, [fixed]);

  const [fieldFocus, setFieldFocus] = useState<{ field: string; tick: number } | null>(null);
  // Field picks belong in Evidence: switch the tab and clear page so that field can land.
  // Re-assert pane on observation writes so a follow-up replace cannot drop it.
  const onResultField = useCallback(
    (index: number, column: string) => {
      setFieldFocus({ field: column, tick: Date.now() });
      if (evidenceReady) {
        update({ observation: String(index), pane: "evidence", page: null });
        return;
      }
      update({
        observation: String(index),
        ...(pane ? { pane } : {}),
      });
    },
    [pane, evidenceReady, update],
  );

  const select = useCallback(
    (index: number) => {
      update({
        observation: String(index),
        ...(pane ? { pane } : {}),
        ...(pane === "evidence" ? { page: null } : {}),
      });
    },
    [pane, update],
  );

  const onToggleInspector = useCallback(() => {
    if (open) {
      update({ inspect: null });
      return;
    }
    update({
      inspect: "1",
      pane: pane ?? (evidenceReady ? "evidence" : "parse"),
    });
  }, [open, pane, evidenceReady, update]);

  const onCollapse = useCallback(() => update({ inspect: null }), [update]);

  const onMode = useCallback(
    (next: Mode) => update(next === "evidence" ? { pane: next, page: null } : { pane: next }),
    [update],
  );

  const onPage = useCallback(
    (next: number) => update({ page: String(next), ...(pane ? { pane } : {}) }, true),
    [update, pane],
  );

  const columns = wide && open ? paneColumns(track.width, split, track.root) : "minmax(0, 1fr)";

  const title = (
    <div className="insp-title">
      <div>
        <h1>Job</h1>
        <p className="job-id">
          Job ID: <code>{jobId}</code>
        </p>
      </div>
    </div>
  );

  return (
    <div className="insp-page-wrap">
      {(job.isPending || missing) && title}
      {job.isPending && <p role="status">Loading job…</p>}
      {job.error && (
        <p role="alert">
          {missing
            ? "There is no such job."
            : isPermanentError(job.error)
              ? "The job could not be loaded. Check your access and try again."
              : "The API is temporarily unavailable. Retrying automatically…"}
        </p>
      )}
      {!missing && !job.isPending && (
        <div
          ref={gridRef}
          className={`insp-grid-page${open ? " insp-open" : ""}${fixed ? " insp-fixed" : ""}`}
          style={{ gridTemplateColumns: columns }}
        >
          <div className="insp-left">
            {title}
            <JobBar
              key={jobId}
              job={job.data}
              jobId={jobId}
              error={job.isError}
              inspectorOpen={open}
              onToggleInspector={onToggleInspector}
            />
            {job.data?.status === "done" ? (
              <section aria-label="Results" className="job-section">
                <JobResults
                  key={jobId}
                  jobId={jobId}
                  displayName={job.data.display_name}
                  selectedIndex={observationIndex}
                  onSelect={select}
                  onField={onResultField}
                  inspectorOpen={open}
                />
              </section>
            ) : null}
          </div>
          {open && wide && <Splitter value={split} onChange={setSplit} containerRef={gridRef} />}
          {open && (
            <aside className="insp-right">
              <Inspector
                key={jobId}
                jobId={jobId}
                job={job.data}
                mode={mode}
                evidenceReady={evidenceReady}
                onCollapse={onCollapse}
                onMode={onMode}
                observationIndex={observationIndex}
                page={page}
                onPage={onPage}
                focusField={fieldFocus}
              />
            </aside>
          )}
        </div>
      )}
    </div>
  );
}

// A drag handle between the panes. Arrow keys move it too, Home and End go to the limits.
function Splitter({
  value,
  onChange,
  containerRef,
}: {
  value: number;
  onChange: (value: number) => void;
  containerRef: React.RefObject<HTMLDivElement | null>;
}) {
  const dragging = useRef(false);
  const clamp = (next: number) => Math.min(0.75, Math.max(0.25, next));
  function move(event: PointerEvent<HTMLDivElement>) {
    const container = containerRef.current;
    if (!dragging.current || container === null) {
      return;
    }
    const rect = container.getBoundingClientRect();
    onChange(clamp((event.clientX - rect.left) / rect.width));
  }
  function key(event: KeyboardEvent<HTMLDivElement>) {
    const step = event.shiftKey ? 0.1 : 0.02;
    if (event.key === "ArrowLeft") onChange(clamp(value - step));
    else if (event.key === "ArrowRight") onChange(clamp(value + step));
    else if (event.key === "Home") onChange(0.25);
    else if (event.key === "End") onChange(0.75);
    else return;
    event.preventDefault();
  }
  return (
    // biome-ignore lint/a11y/useSemanticElements: a window splitter is a separator that takes focus
    <div
      role="separator"
      tabIndex={0}
      aria-orientation="vertical"
      aria-label="Resize the table and the inspector"
      aria-valuemin={25}
      aria-valuemax={75}
      aria-valuenow={Math.round(value * 100)}
      className="insp-handle"
      onPointerDown={(event) => {
        dragging.current = true;
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={move}
      onPointerUp={() => {
        dragging.current = false;
      }}
      onKeyDown={key}
      onDoubleClick={() => onChange(SPLIT_DEFAULT)}
    />
  );
}
