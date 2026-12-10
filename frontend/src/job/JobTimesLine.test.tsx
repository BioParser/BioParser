import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { JobStatusFullResponse } from "../api/client";
import { JobTimesLine } from "./JobTimesLine";

const base = {
  job_id: "j",
  display_name: "x.pdf",
  title: null,
  parser: "mineru",
  extractor: "default",
  created_at: "2026-12-01T10:00:00Z",
  document_checksum: "a".repeat(64),
  parsing_started_at: "2026-12-01T10:01:00Z",
  parsed_at: "2026-12-01T10:02:00Z",
  extracting_started_at: "2026-12-01T10:02:30Z",
  finished_at: "2026-12-01T10:05:00Z",
  waiting_for: null,
  waiting_since: null,
  status: "done",
} satisfies JobStatusFullResponse;

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("JobTimesLine", () => {
  it("shows parse, extraction and total for a done job", () => {
    render(<JobTimesLine job={{ ...base, status: "done" }} />);
    expect(screen.getByText("Parse")).toBeDefined();
    expect(screen.getByText("1 min")).toBeDefined();
    expect(screen.getByText("Extraction")).toBeDefined();
    expect(screen.getByText("2 min 30 s")).toBeDefined();
    expect(screen.getByText("Total")).toBeDefined();
    expect(screen.getByText("5 min")).toBeDefined();
  });

  it("notes when a failed job ended", () => {
    render(
      <JobTimesLine
        job={{
          ...base,
          status: "failed",
          error: { code: "timeout" },
          failed_stage: "extracting",
        }}
      />,
    );
    expect(screen.getByText(/until it failed/)).toBeDefined();
  });
});
