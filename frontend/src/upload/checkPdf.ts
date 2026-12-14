// The API's default upload limit (DEFAULT_MAX_UPLOAD_BYTES in src/bioparser/api/config.py).
// Used only until GET /api/upload-limits answers, or if that call fails.
export const DEFAULT_MAX_UPLOAD_BYTES = 20 * 1024 * 1024;

// The first bytes of every PDF (_PDF_MAGIC in src/bioparser/api/uploads.py).
const PDF_MAGIC = "%PDF-";

export const NOT_PDF = "Not a PDF file.";
export const EMPTY = "The file is empty.";
export const NO_PDF_HEADER = "The file does not start with %PDF-, so it is not a PDF.";

// "20 MiB", "1.5 MiB".
export function formatMiB(bytes: number): string {
  return `${Number((bytes / (1024 * 1024)).toFixed(1))} MiB`;
}

// A file's size for the list: KiB below 1000 KiB, so a small PDF does not read as 0 MiB and
// none reads as 1024 KiB.
export function formatFileSize(bytes: number): string {
  const kib = Math.max(1, Math.round(bytes / 1024));
  return kib < 1000 ? `${kib} KiB` : formatMiB(bytes);
}

export function tooLarge(maxBytes: number): string {
  return `The file is over ${formatMiB(maxBytes)}.`;
}

const ACCEPTED_PDF_TYPES = new Set([
  "",
  "application/pdf",
  "application/x-pdf",
  "application/octet-stream",
]);

// The checks the API makes, so a file that would be refused is not sent. (The API checks
// the size before the type; the order does not change what the curator sees.) Returns why
// the file is refused, or null when it can be sent.
export async function checkPdf(file: File, maxBytes: number): Promise<string | null> {
  // Accept standard PDF MIME types as well as empty MIME (common on some browsers/OS configs)
  // and let the %PDF- magic header below verify actual file content.
  if (!ACCEPTED_PDF_TYPES.has(file.type.toLowerCase())) {
    return NOT_PDF;
  }
  if (file.size === 0) {
    return EMPTY;
  }
  if (file.size > maxBytes) {
    return tooLarge(maxBytes);
  }
  // Read only the first bytes, not the whole file.
  const start = await file.slice(0, PDF_MAGIC.length).text();
  return start === PDF_MAGIC ? null : NO_PDF_HEADER;
}
