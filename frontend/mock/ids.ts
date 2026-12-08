// Fixture job ids for the shared mock API. Kept in a tiny module so Playwright can import
// them without loading the MinerU parse.
export const IDS = {
  queued: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  waitingParser: "88888888-8888-4888-8888-888888888888",
  parsing: "33333333-3333-4333-8333-333333333333",
  parsed: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
  waitingExtractor: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
  extracting: "44444444-4444-4444-8444-444444444444",
  failedQueued: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
  failedParsing: "99999999-9999-4999-8999-999999999999",
  failedParsed: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
  failedExtracting: "77777777-7777-4777-8777-777777777777",
  noObservations: "55555555-5555-4555-8555-555555555555",
  done: "11111111-1111-4111-8111-111111111111",
  doneTables: "22222222-2222-4222-8222-222222222222",
  doneSecond: "ffffffff-ffff-4fff-8fff-ffffffffffff",
  doneFull: "12121212-1212-4212-8212-121212121212",
  doneRanges: "abababab-abab-4aba-8aba-abababababab",
  queuedSecond: "66666666-6666-4666-8666-666666666666",
} as const;

// The checksum of "%PDF-1.7\n", the bytes the narrow Start a job spec uploads. Its title has
// no spaces, so the note and the picker wrap at a phone width.
export const LONG_NAME =
  "a-very-long-file-name-without-spaces-from-a-journal-supplement-2021-s3.pdf";
export const STORED_SUM = "0716f9264c9fe19f5d7455276107f3ddcc1d3497f63d60689a73558ae8a1bf5e";
export const STORED_TITLE = "A-stored-document-title-without-spaces-".repeat(4);
