import type { IncomingMessage, ServerResponse } from "node:http";
import type { Connect } from "vite";
import { emptyEts, emptyExtraction, ets, extraction, parserJson, pdfBytes } from "./data.ts";
import { INITIAL_JOBS, jobJson, type MockJob } from "./jobs.ts";

// A mock API for `npm run dev:mock` and for Playwright's `vite preview`. Adding an endpoint
// is one entry in ROUTES. Job routes share the fixture list, which DELETE can change.

type Ctx = {
  jobs: MockJob[];
  response: ServerResponse;
  request: IncomingMessage;
};

type Route = {
  method?: string;
  pattern: RegExp;
  handle: (ctx: Ctx, match: RegExpMatchArray) => void;
};

function send(response: ServerResponse, status: number, body: unknown) {
  response.statusCode = status;
  response.setHeader("content-type", "application/json");
  response.end(JSON.stringify(body));
}

function notReady(message: string) {
  return { detail: { code: "artifact_not_ready", message } };
}

function findJob(jobs: MockJob[], id: string) {
  const index = jobs.findIndex((item) => item.id === id);
  return { index, job: index >= 0 ? jobs[index] : undefined };
}

function jobRoute(
  pattern: RegExp,
  handle: (ctx: Ctx, job: MockJob, index: number) => void,
  method?: string,
): Route {
  return {
    method,
    pattern,
    handle: (ctx, match) => {
      const { index, job } = findJob(ctx.jobs, match[1] ?? "");
      if (job === undefined) {
        send(ctx.response, 404, { detail: { code: "not_found", message: "Not found" } });
        return;
      }
      handle(ctx, job, index);
    },
  };
}

const ROUTES: Route[] = [
  { pattern: /^\/ready$/, handle: ({ response }) => send(response, 200, { status: "ready" }) },
  {
    pattern: /^\/api\/jobs$/,
    handle: ({ jobs, response, request }) => {
      const url = new URL(request.url ?? "/", "http://localhost");
      const status = url.searchParams.get("status");
      const parser = url.searchParams.get("parser");
      const matched = jobs.filter(
        (item) =>
          (status === null || status === "" || item.status === status) &&
          (parser === null || parser === "" || item.parser === parser),
      );
      send(response, 200, matched.map(jobJson));
    },
  },
  {
    pattern: /^\/api\/upload-limits$/,
    handle: ({ response }) => send(response, 200, { max_upload_bytes: 20971520 }),
  },
  {
    pattern: /^\/api\/documents\/[^/]+\/file$/,
    handle: ({ response }) => {
      response.setHeader("content-type", "application/pdf");
      response.end(pdfBytes);
    },
  },
  jobRoute(
    /^\/api\/jobs\/([^/]+)$/,
    ({ jobs, response }, _job, index) => {
      jobs.splice(index, 1);
      response.statusCode = 204;
      response.end();
    },
    "DELETE",
  ),
  jobRoute(/^\/api\/jobs\/([^/]+)$/, ({ response }, item) => send(response, 200, jobJson(item))),
  jobRoute(
    /^\/api\/jobs\/([^/]+)\/cancel$/,
    ({ jobs, response }, item, index) => {
      if (item.status === "done" || item.status === "failed" || item.status === "cancelled") {
        send(response, 409, {
          detail: {
            code: "job_already_finished",
            message: "The job is already done, failed or cancelled, so it cannot be cancelled.",
          },
        });
        return;
      }
      const cancelled = {
        ...item,
        status: "cancelled" as const,
        cancelledStage: item.status,
      };
      jobs[index] = cancelled;
      send(response, 200, {
        job_id: item.id,
        status: "cancelled",
        cancelled_stage: item.status,
      });
    },
    "POST",
  ),
  {
    method: "PATCH",
    pattern: /^\/api\/documents\/([^/]+)$/,
    handle: ({ jobs, response, request }, match) => {
      const chunks: Buffer[] = [];
      request.on("data", (chunk) => chunks.push(Buffer.from(chunk)));
      request.on("end", () => {
        const body = JSON.parse(Buffer.concat(chunks).toString() || "{}") as {
          title?: string | null;
        };
        const title = body.title?.trim() || null;
        for (const job of jobs) job.title = title;
        send(response, 200, { checksum: match[1], title });
      });
    },
  },
  jobRoute(/^\/api\/jobs\/([^/]+)\/artifacts\/parser$/, ({ response }, item) => {
    if (!item.parserArtifact) {
      send(response, 409, notReady("The job has no parser artifact yet."));
      return;
    }
    response.setHeader("content-type", "application/json");
    response.end(parserJson);
  }),
  jobRoute(/^\/api\/jobs\/([^/]+)\/ets$/, ({ response }, item) =>
    sendResults(response, item, true),
  ),
  jobRoute(/^\/api\/jobs\/([^/]+)\/artifacts\/extraction$/, ({ response }, item) =>
    sendResults(response, item, false),
  ),
];

function sendResults(response: ServerResponse, item: MockJob, asEts: boolean) {
  if (item.extraction === "none") {
    send(response, 409, notReady("The job has no results yet."));
    return;
  }
  if (item.extraction === "empty") {
    send(response, 200, asEts ? emptyEts : emptyExtraction);
    return;
  }
  send(response, 200, asEts ? ets : extraction);
}

export function attachMock(middlewares: Connect.Server) {
  const jobs = [...INITIAL_JOBS];
  middlewares.use((request, response, next) => {
    const path = new URL(request.url ?? "/", "http://localhost").pathname;
    if (path !== "/ready" && !path.startsWith("/api/")) return next();
    const method = (request.method ?? "GET").toUpperCase();
    for (const route of ROUTES) {
      if (route.method !== undefined && route.method !== method) continue;
      const match = path.match(route.pattern);
      if (match === null) continue;
      route.handle({ jobs, response, request }, match);
      return;
    }
    send(response, 404, { detail: { code: "not_found", message: "Not found" } });
  });
}
