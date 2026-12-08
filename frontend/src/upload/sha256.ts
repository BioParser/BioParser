// The checksum the API stores a PDF under (sha256_bytes in src/bioparser/hashing.py), so the
// page can tell a PDF the API already has before uploading it. Null when the browser cannot
// hash: crypto.subtle exists only in a secure context (HTTPS or localhost).
export async function sha256Hex(file: Blob): Promise<string | null> {
  const subtle = globalThis.crypto?.subtle;
  if (subtle === undefined) {
    return null;
  }
  const digest = await subtle.digest("SHA-256", new Uint8Array(await file.arrayBuffer()));
  return Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
}
