import { describe, expect, it } from "vitest";
import { formatDuration, isoDuration, jobTimes } from "./jobTiming";

const created = "2026-12-01T10:00:00Z";
const none = {
  parsing_started_at: null,
  parsed_at: null,
  extracting_started_at: null,
  finished_at: null,
};

describe("formatDuration", () => {
  it.each([
    [0, "under 1 s"],
    [999, "under 1 s"],
    [45_000, "45 s"],
    [60_000, "1 min"],
    [134_000, "2 min 14 s"],
    [3_600_000, "1 h"],
    [3_900_000, "1 h 5 min"],
    // Only the two largest units: the seconds of a job over an hour do not matter.
    [3_905_000, "1 h 5 min"],
    [3_601_000, "1 h"],
    [183_600_000, "2 d 3 h"],
  ])("shows %i ms as %s", (ms, text) => {
    expect(formatDuration(ms)).toBe(text);
  });

  it("writes an HTML duration for a time element", () => {
    expect(isoDuration(134_500)).toBe("PT134S");
  });
});

describe("jobTimes", () => {
  it("times each stage of a done job and the whole job from its creation", () => {
    const times = jobTimes(
      {
        status: "done",
        created_at: created,
        parsing_started_at: "2026-12-01T10:01:00Z",
        parsed_at: "2026-12-01T10:03:00Z",
        extracting_started_at: "2026-12-01T10:04:00Z",
        finished_at: "2026-12-01T10:09:30Z",
      },
      Date.parse("2026-12-02T00:00:00Z"),
    );
    expect(times).toEqual({
      parse: 120_000,
      extraction: 330_000,
      // Queue time and waiting count toward the total, which ends at the result, not now.
      total: 570_000,
      running: false,
    });
  });

  it("counts a running job's total up to now", () => {
    const times = jobTimes(
      {
        ...none,
        status: "parsing",
        created_at: created,
        parsing_started_at: "2026-12-01T10:00:05Z",
      },
      Date.parse("2026-12-01T10:00:42Z"),
    );
    expect(times).toEqual({ parse: null, extraction: null, total: 42_000, running: true });
  });

  it("gives a failed job no extraction time, but keeps its parse time and when it ended", () => {
    const times = jobTimes(
      {
        status: "failed",
        created_at: created,
        parsing_started_at: "2026-12-01T10:00:10Z",
        parsed_at: "2026-12-01T10:00:40Z",
        extracting_started_at: "2026-12-01T10:01:00Z",
        finished_at: "2026-12-01T10:02:00Z",
      },
      Date.now(),
    );
    expect(times).toEqual({ parse: 30_000, extraction: null, total: 120_000, running: false });
  });

  it("has no times for a finished job older than the stage times", () => {
    expect(jobTimes({ ...none, status: "done", created_at: created }, Date.now())).toEqual({
      parse: null,
      extraction: null,
      total: null,
      running: false,
    });
  });

  it("gives no time for an end before its start", () => {
    const times = jobTimes(
      { ...none, status: "parsing", created_at: created },
      Date.parse("2026-12-01T09:59:00Z"),
    );
    expect(times.total).toBeNull();
  });
});
