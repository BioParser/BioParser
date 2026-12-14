import { type DragEvent, type FormEvent, useEffect, useRef, useState } from "react";
import { Link } from "react-router";
import {
  ApiError,
  type CreateJobRequest,
  type DocumentMetadataResponse,
  getUploadLimits,
  listDocuments,
  startDocumentJob,
  updateDocumentTitle,
  uploadDocument,
} from "../api/client";
import {
  checkPdf,
  DEFAULT_MAX_UPLOAD_BYTES,
  formatFileSize,
  formatMiB,
  tooLarge,
} from "../upload/checkPdf";
import { sha256Hex } from "../upload/sha256";

// The extractors a curator can choose from. The keys come from the API's schema
// (ExtractorName in src/bioparser/extractor_names.py), so tsc fails when a name is added,
// removed or renamed there and not here. Choosing traits is #32.
type ExtractorName = CreateJobRequest["extractor"];
const EXTRACTOR_LABELS: Record<ExtractorName, string> = { default: "Default" };
const EXTRACTORS = Object.entries(EXTRACTOR_LABELS) as [ExtractorName, string][];

// The most files that can wait in the list to be sent. The API has no such limit: this only
// keeps an accidental drop of a whole folder from starting a job for every file in it.
export const MAX_FILES_PER_BATCH = 10;

// What happened to one file. A row without a result has not been sent yet.
type FileResult =
  | { state: "rejected"; reason: string }
  | { state: "sending" }
  | { state: "started"; jobId: string }
  | { state: "failed"; reason: string; status?: number };

// Where a row's PDF comes from: a file picked or dropped here, or a PDF the API already has.
// A file's checksum is undefined while it is being hashed and null when it cannot be.
type Source =
  | { kind: "file"; file: File; checksum: string | null | undefined }
  | { kind: "stored"; document: DocumentMetadataResponse };

type Row = { id: number; source: Source; title: string; result: FileResult | null };

// Row ids only have to be unique on this page, for React's keys.
let nextRowId = 0;

// The same file picked twice: the browser gives no path, so name, size and change time.
function fileKey(file: File): string {
  return `${file.name}\u0000${file.size}\u0000${file.lastModified}`;
}

// A file in the list blocks the same file from being added again while it waits or after it
// started a job. One whose upload or start failed can be added again, to try once more.
function blocksDuplicate(row: Row): boolean {
  return row.result === null || row.result.state !== "failed";
}

// The checksum a row's PDF is stored under, when it is known.
function rowChecksum(row: Row): string | null | undefined {
  return row.source.kind === "file" ? row.source.checksum : row.source.document.checksum;
}

// The name the dashboard shows for a PDF.
function documentName(document: DocumentMetadataResponse): string {
  return document.title || document.display_name || "Unnamed PDF";
}

function rowName(row: Row): string {
  return row.source.kind === "file" ? row.source.file.name : documentName(row.source.document);
}

// Unsent rows that are the same PDF as a row above them, each with that first row. A hash can
// show this only after the row was added: a picked file is matched on name, size and change
// time until then. A file that cannot be hashed and a row that failed never match.
function laterDuplicates(rows: Row[]): { row: Row; first: Row }[] {
  const firsts = new Map<string, Row>();
  const duplicates: { row: Row; first: Row }[] = [];
  for (const row of rows) {
    const checksum = rowChecksum(row);
    if (!checksum || !blocksDuplicate(row)) {
      continue;
    }
    const first = firsts.get(checksum);
    if (first === undefined) {
      firsts.set(checksum, row);
    } else if (row.result === null) {
      duplicates.push({ row, first });
    }
  }
  return duplicates;
}

function fileCount(count: number): string {
  return count === 1 ? "1 file" : `${count} files`;
}

export function StartJobPage() {
  const [rows, setRows] = useState<Row[]>([]);
  const [extractor, setExtractor] = useState<ExtractorName>("default");
  const [sending, setSending] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [maxBytes, setMaxBytes] = useState(DEFAULT_MAX_UPLOAD_BYTES);
  // The PDFs the API already has: null until it answers, "failed" if it does not.
  const [documents, setDocuments] = useState<DocumentMetadataResponse[] | "failed" | null>(null);
  // The checksum chosen in the stored-PDF picker, or "" for none.
  const [picked, setPicked] = useState("");
  // Why some of the files just picked or dropped were not added, or null.
  const [notice, setNotice] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const batch = useRef<AbortController | null>(null);
  // Each unsent row's Remove button, so focus can move on when a row goes away.
  const removeButtons = useRef(new Map<number, HTMLButtonElement>());
  // After a removal: the row whose button gets focus, or null for the file input.
  const focusAfterRemove = useRef<number | null | undefined>(undefined);

  // Leaving the page (a nav link, or the key screen after a 401) stops the batch, so no
  // upload or job starts that the curator cannot see.
  useEffect(() => () => batch.current?.abort(), []);

  // The limit the API runs with. Until it answers, or if it fails, the default is used;
  // the API still enforces its own limit either way.
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  useEffect(() => {
    let current = true;
    getUploadLimits()
      .then((limits) => {
        if (!current) {
          return;
        }
        setMaxBytes((prev) => {
          const next = limits.max_upload_bytes;
          if (next > prev) {
            // Re-check any unsent file rows skipped under the smaller initial default limit.
            for (const row of rowsRef.current) {
              if (
                row.result === null &&
                row.source.kind === "file" &&
                row.source.checksum === null &&
                row.source.file.size > prev &&
                row.source.file.size <= next
              ) {
                const file = row.source.file;
                void checkPdf(file, next)
                  .then((problem) => (problem === null ? sha256Hex(file) : null))
                  .then((checksum) => {
                    if (current && checksum !== null) {
                      setRows((existing) =>
                        existing.map((item) =>
                          item.id === row.id && item.source.kind === "file"
                            ? { ...item, source: { ...item.source, checksum } }
                            : item,
                        ),
                      );
                    }
                  })
                  .catch(() => {});
              }
            }
          }
          return next;
        });
      })
      .catch(() => {});
    return () => {
      current = false;
    };
  }, []);

  // The PDFs already stored, to mark a file the API already has and to start a job from one
  // without uploading it again.
  useEffect(() => {
    const controller = new AbortController();
    listDocuments(controller.signal)
      .then(setDocuments)
      .catch(() => {
        if (!controller.signal.aborted) {
          setDocuments("failed");
        }
      });
    return () => controller.abort();
  }, []);

  // Only the drop zone takes files. A drop anywhere else must not open the PDF and leave
  // the app, which would also stop the batch. Non-file drags (such as text into a title field)
  // are left to the browser.
  useEffect(() => {
    const block = (event: globalThis.DragEvent) => {
      if (event.dataTransfer?.types?.includes("Files")) {
        event.preventDefault();
      }
    };
    window.addEventListener("dragover", block);
    window.addEventListener("drop", block);
    return () => {
      window.removeEventListener("dragover", block);
      window.removeEventListener("drop", block);
    };
  }, []);

  // Keyboard focus was on a Remove button that is gone: it moves to the next row's button,
  // or to the file input when no unsent row is left.
  // biome-ignore lint/correctness/useExhaustiveDependencies: runs after each change to the rows.
  useEffect(() => {
    const target = focusAfterRemove.current;
    if (target === undefined) {
      return;
    }
    focusAfterRemove.current = undefined;
    const button = target === null ? undefined : removeButtons.current.get(target);
    (button ?? inputRef.current)?.focus();
  }, [rows]);

  // A row whose hash shows it is the same PDF as a row above it is taken out, so one batch
  // never starts the same job twice. Start stays disabled until it is gone.
  useEffect(() => {
    const duplicates = laterDuplicates(rows);
    if (duplicates.length === 0) {
      return;
    }
    const dropped = new Set(duplicates.map(({ row }) => row.id));
    setRows((current) => current.filter((row) => !dropped.has(row.id)));
    const reasons = duplicates.map(
      ({ row, first }) =>
        `${rowName(row)} not added: it is the same PDF as ${rowName(first)}, already in the list.`,
    );
    // Added to what the last pick said, which may still be on the page.
    setNotice((current) => [current, ...reasons].filter(Boolean).join(" "));
  }, [rows]);

  const stored = Array.isArray(documents) ? documents : [];
  const storedByChecksum = new Map(stored.map((document) => [document.checksum, document]));

  // The stored PDF a row is, with its current name, or undefined for a new or unhashed file.
  function storedDocument(row: Row): DocumentMetadataResponse | undefined {
    const checksum = rowChecksum(row);
    if (!checksum) {
      return undefined;
    }
    return (
      storedByChecksum.get(checksum) ??
      (row.source.kind === "stored" ? row.source.document : undefined)
    );
  }

  function setChecksum(id: number, checksum: string | null) {
    setRows((current) =>
      current.map((row) =>
        row.id === id && row.source.kind === "file"
          ? { ...row, source: { ...row.source, checksum } }
          : row,
      ),
    );
  }

  // Adds the files to the end of the list. Rows already there keep their place and result.
  function addFiles(files: File[]) {
    if (files.length === 0) {
      return;
    }
    const taken = new Set(
      rows
        .filter(blocksDuplicate)
        .flatMap((row) => (row.source.kind === "file" ? [fileKey(row.source.file)] : [])),
    );
    const failedTitles = new Map<string, string>();
    for (const row of rows) {
      if (row.source.kind === "file" && row.result?.state === "failed") {
        failedTitles.set(fileKey(row.source.file), row.title);
      }
    }
    let room = MAX_FILES_PER_BATCH - rows.filter((row) => row.result === null).length;
    const added: Row[] = [];
    const duplicates: string[] = [];
    let overCap = 0;
    for (const file of files) {
      const key = fileKey(file);
      if (taken.has(key)) {
        duplicates.push(file.name);
      } else if (room <= 0) {
        overCap++;
      } else {
        taken.add(key);
        room--;
        added.push({
          id: nextRowId++,
          source: { kind: "file", file, checksum: undefined },
          title: failedTitles.get(key) ?? "",
          result: null,
        });
      }
    }
    setRows([...rows, ...added]);
    // The hash names the stored PDF a file is, if any. Check file type, size, and %PDF-
    // magic header first so an oversized or non-PDF drop is never loaded into RAM to hash.
    // A file that cannot be hashed is still sent: the API hashes it again and keeps one
    // document per checksum either way.
    for (const row of added) {
      if (row.source.kind === "file") {
        const file = row.source.file;
        void checkPdf(file, maxBytes)
          .then((problem) => (problem === null ? sha256Hex(file) : null))
          .then((checksum) => setChecksum(row.id, checksum))
          .catch(() => setChecksum(row.id, null));
      }
    }
    const reasons: string[] = [];
    if (duplicates.length === 1) {
      reasons.push(`${duplicates[0]} is already in the list.`);
    } else if (duplicates.length > 1) {
      reasons.push(`${fileCount(duplicates.length)} are already in the list.`);
    }
    if (overCap > 0) {
      reasons.push(
        `${fileCount(overCap)} not added: up to ${MAX_FILES_PER_BATCH} PDFs can wait to be sent.`,
      );
    }
    setNotice(reasons.length > 0 ? reasons.join(" ") : null);
  }

  // Adds a PDF the API already has, so its job starts without an upload.
  function addStored(checksum: string) {
    const document = storedByChecksum.get(checksum);
    if (document === undefined) {
      return;
    }
    setPicked("");
    const name = documentName(document);
    if (rows.some((row) => blocksDuplicate(row) && rowChecksum(row) === checksum)) {
      setNotice(`${name} is already in the list.`);
      return;
    }
    if (rows.filter((row) => row.result === null).length >= MAX_FILES_PER_BATCH) {
      setNotice(`${name} not added: up to ${MAX_FILES_PER_BATCH} PDFs can wait to be sent.`);
      return;
    }
    let failedTitle = "";
    for (const row of rows) {
      if (row.result?.state === "failed" && rowChecksum(row) === checksum) {
        failedTitle = row.title;
      }
    }
    setRows([
      ...rows,
      { id: nextRowId++, source: { kind: "stored", document }, title: failedTitle, result: null },
    ]);
    setNotice(null);
  }

  // Keeps the stored list current after an upload or a new title, in its place in the list.
  function remember(document: DocumentMetadataResponse) {
    setDocuments((current) => {
      if (!Array.isArray(current)) {
        return current;
      }
      return current.some((item) => item.checksum === document.checksum)
        ? current.map((item) => (item.checksum === document.checksum ? document : item))
        : [document, ...current];
    });
  }

  function removeRow(id: number) {
    const unsent = rows.filter((row) => row.result === null);
    const index = unsent.findIndex((row) => row.id === id);
    const next = unsent[index + 1] ?? unsent[index - 1];
    focusAfterRemove.current = next?.id ?? null;
    setRows(rows.filter((row) => row.id !== id));
    setNotice(null);
  }

  function clearRows() {
    setRows([]);
    setNotice(null);
  }

  function setResult(id: number, result: FileResult) {
    setRows((current) => current.map((row) => (row.id === id ? { ...row, result } : row)));
  }

  function handleDragOver(event: DragEvent<HTMLDivElement>) {
    // Without this, the browser opens the dropped file instead of handing it to the page.
    event.preventDefault();
    setDragging(true);
  }

  function handleDragLeave(event: DragEvent<HTMLDivElement>) {
    // Moving over a child of the drop zone also fires dragleave on the zone.
    if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
      setDragging(false);
    }
  }

  function handleDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    setDragging(false);
    if (sending) {
      return;
    }
    addFiles(Array.from(event.dataTransfer.files));
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const controller = new AbortController();
    batch.current = controller;
    setSending(true);
    setNotice(null);
    try {
      // One file at a time: the API reads each upload into memory, and the results then show
      // in the order of the list.
      for (const row of rows) {
        if (controller.signal.aborted) {
          break;
        }
        if (row.result !== null) {
          continue;
        }
        setResult(row.id, { state: "sending" });
        const result = await processRow(
          row.source,
          row.title,
          extractor,
          maxBytes,
          remember,
          controller.signal,
        );
        setResult(row.id, result);
        // The key was refused: every other file would get a 401 too.
        if (result.state === "failed" && result.status === 401) {
          break;
        }
      }
    } finally {
      // Always release the form, whatever happened to the files.
      setSending(false);
    }
  }

  const unsent = rows.some((row) => row.result === null);
  // Start waits until the page knows which rows are PDFs the API already has: a title on one
  // renames it for all of its jobs, and the curator must see that before the title is sent.
  // That needs the stored list (or its failure) and every waiting file's hash (or null), and
  // no duplicate left to take out.
  const checking =
    unsent &&
    (documents === null ||
      rows.some(
        (row) =>
          row.result === null && row.source.kind === "file" && row.source.checksum === undefined,
      ) ||
      laterDuplicates(rows).length > 0);
  const done = rows.length > 0 && !sending && !unsent;
  const started = rows.filter((row) => row.result?.state === "started").length;

  return (
    <>
      <h1>Start a job</h1>
      <p className="page-lead">Each PDF becomes its own job.</p>
      {/* The PDFs first, then the settings and Start. The list grows at the bottom. */}
      <form id="start-job-form" onSubmit={handleSubmit} className="job-form">
        <fieldset disabled={sending} className="job-fieldset">
          {/* biome-ignore lint/a11y/noStaticElementInteractions: dropping is a shortcut; the file input inside does the same with a keyboard. */}
          <div
            className={dragging ? "job-drop job-drop-active" : "job-drop"}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
          >
            <label className="job-field">
              Add PDF files
              <input
                ref={inputRef}
                type="file"
                name="files"
                multiple
                accept="application/pdf,.pdf"
                onChange={(event) => {
                  const input = event.currentTarget;
                  // Copied first: emptying the input also empties its FileList.
                  addFiles(Array.from(input.files ?? []));
                  // The list below shows what was added. An empty input does not name only
                  // the last pick, and picking a removed file again still fires onChange.
                  input.value = "";
                }}
              />
            </label>
            <p className="job-drop-hint">
              or drop them here. Up to {MAX_FILES_PER_BATCH} PDFs, {formatMiB(maxBytes)} each.
            </p>
          </div>
          {stored.length > 0 && (
            <div className="job-stored">
              <label className="job-field">
                Or add a PDF already in BioParser
                <select value={picked} onChange={(event) => setPicked(event.currentTarget.value)}>
                  <option value="">Choose a PDF…</option>
                  {stored.map((document) => (
                    <option key={document.checksum} value={document.checksum}>
                      {storedLabel(document)}
                    </option>
                  ))}
                </select>
              </label>
              <button type="button" disabled={picked === ""} onClick={() => addStored(picked)}>
                Add to list
              </button>
            </div>
          )}
          {documents === "failed" && (
            <p className="job-drop-hint">The PDFs already in BioParser could not be loaded.</p>
          )}
          {/* Not a status region: the batch summary below is the page's status. */}
          <p className="job-notice" aria-live="polite">
            {notice}
          </p>
          <fieldset className="job-parsers">
            <legend>Extractor</legend>
            {EXTRACTORS.map(([name, label]) => (
              <div key={name} className="job-parser">
                <label>
                  <input
                    type="radio"
                    name="extractor"
                    value={name}
                    checked={extractor === name}
                    onChange={() => setExtractor(name)}
                  />{" "}
                  {label}
                </label>
              </div>
            ))}
          </fieldset>
        </fieldset>
        <div className="job-actions">
          <button type="submit" disabled={sending || !unsent || checking}>
            {sending ? "Starting jobs…" : checking ? "Checking files…" : "Start jobs"}
          </button>
          <button type="button" onClick={clearRows} disabled={sending || rows.length === 0}>
            Clear list
          </button>
        </div>
        {/* Last, so adding files does not move the parser choice or the Start button. */}
        {rows.length > 0 && (
          <>
            <p id="start-title-help" className="job-drop-hint">
              The title applies to every job of a PDF. Leave it blank to keep a stored PDF’s title
              or use the filename.
            </p>
            <ul aria-label="Files" className="job-files">
              {rows.map((row) => {
                const name = rowName(row);
                // Shown only before sending: once a new file is uploaded, the API has it too.
                const existing = row.result === null ? storedDocument(row) : undefined;
                const existingId = `job-file-existing-${row.id}`;
                const size =
                  row.source.kind === "file"
                    ? row.source.file.size
                    : row.source.document.size_bytes;
                return (
                  <li key={row.id} className="job-file">
                    <span className="job-file-name">{name}</span>
                    <span className="job-file-size">{formatFileSize(size)}</span>
                    {existing !== undefined && (
                      <p id={existingId} className="job-file-existing">
                        Already in BioParser as “{documentName(existing)}”. A new title renames this
                        PDF for all of its jobs.
                      </p>
                    )}
                    <label className="job-file-title">
                      Title (optional)
                      <input
                        type="text"
                        form="start-job-form"
                        aria-label={`Title for ${name}`}
                        aria-describedby={
                          existing !== undefined
                            ? `${existingId} start-title-help`
                            : "start-title-help"
                        }
                        placeholder={existing !== undefined ? documentName(existing) : undefined}
                        maxLength={500}
                        value={row.title}
                        disabled={sending || row.result !== null}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") event.preventDefault();
                        }}
                        onChange={(event) => {
                          const title = event.currentTarget.value;
                          setRows((current) =>
                            current.map((item) => (item.id === row.id ? { ...item, title } : item)),
                          );
                        }}
                      />
                    </label>
                    <FileStatus result={row.result} />
                    {row.result === null && (
                      <button
                        type="button"
                        className="job-file-remove"
                        aria-label={`Remove ${name}`}
                        disabled={sending}
                        onClick={() => removeRow(row.id)}
                        ref={(button) => {
                          if (button === null) {
                            removeButtons.current.delete(row.id);
                          } else {
                            removeButtons.current.set(row.id, button);
                          }
                        }}
                      >
                        Remove
                      </button>
                    )}
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </form>
      {/* Always on the page, so a screen reader announces the text when it appears. */}
      <p role="status">{done && `${started} of ${rows.length} files started a job.`}</p>
    </>
  );
}

// A stored PDF in the picker: its name, the file it was uploaded as when it has a title, and
// its size.
function storedLabel(document: DocumentMetadataResponse): string {
  const file = document.title && document.display_name ? `, ${document.display_name}` : "";
  return `${documentName(document)} (${formatFileSize(document.size_bytes)}${file})`;
}

function FileStatus({ result }: { result: FileResult | null }) {
  if (result === null) {
    return <span className="job-file-status">Not sent yet</span>;
  }
  switch (result.state) {
    case "sending":
      return <span className="job-file-status">Sending…</span>;
    case "started":
      return (
        <span className="job-file-status">
          Job <Link to={`/jobs/${encodeURIComponent(result.jobId)}`}>{result.jobId}</Link>
        </span>
      );
    case "rejected":
    case "failed":
      return <span className="job-file-status job-file-error">{result.reason}</span>;
  }
}

// Stores the PDF (a file is checked and uploaded, a stored PDF only gets its new title), then
// starts its job. Never throws: every failure, the file check included, becomes a result to
// show, so one file cannot stop the batch or lock the form.
async function processRow(
  source: Source,
  title: string,
  extractor: ExtractorName,
  maxBytes: number,
  remember: (document: DocumentMetadataResponse) => void,
  signal: AbortSignal,
): Promise<FileResult> {
  try {
    let checksum: string;
    if (source.kind === "file") {
      // Rejects with NotReadableError when the file changed on disk after it was picked.
      const reason = await checkPdf(source.file, maxBytes);
      if (reason !== null) {
        return { state: "rejected", reason };
      }
      const document = await uploadDocument(source.file, title, signal);
      remember(document);
      checksum = document.checksum;
    } else {
      checksum = source.document.checksum;
      // A blank title keeps the current one, as it does for an upload.
      if (title.trim()) {
        remember(await updateDocumentTitle(checksum, title, signal));
      }
    }
    const job = await startDocumentJob(checksum, { parser: "mineru", extractor }, signal);
    return { state: "started", jobId: job.job_id };
  } catch (error) {
    const status = error instanceof ApiError ? error.status : undefined;
    return { state: "failed", reason: failureReason(error, maxBytes), status };
  }
}

function failureReason(error: unknown, maxBytes: number): string {
  if (error instanceof ApiError) {
    // A 413 can come from a proxy in front of the API, with a plain-text body and no message.
    return error.status === 413 ? tooLarge(maxBytes) : error.message;
  }
  if (error instanceof DOMException && error.name === "AbortError") {
    return "Stopped.";
  }
  if (error instanceof DOMException) {
    // NotReadableError or NotFoundError: the file changed or was removed after it was picked.
    return "The file cannot be read. Pick it again.";
  }
  // fetch rejects with a TypeError when the request never got an answer.
  return "The API could not be reached. Try again.";
}
