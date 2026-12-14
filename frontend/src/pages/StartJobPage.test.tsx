import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { afterEach, beforeEach, describe, expect, it, type Mock, vi } from "vitest";
import { clearApiKey, setApiKey } from "../api/apiKey";
import type { DocumentMetadataResponse } from "../api/client";
import { routes } from "../routes";
import { DEFAULT_MAX_UPLOAD_BYTES, NO_PDF_HEADER, NOT_PDF, tooLarge } from "../upload/checkPdf";
import { sha256Hex } from "../upload/sha256";
import { MAX_FILES_PER_BATCH } from "./StartJobPage";

// Vitest globals are off, so Testing Library cannot register its cleanup by itself.
afterEach(cleanup);

beforeEach(() => {
  setApiKey("test-key", false);
});

afterEach(() => {
  vi.unstubAllGlobals();
  clearApiKey("forgotten");
  sessionStorage.clear();
  localStorage.clear();
});

// A PDF whose bytes, and so its checksum, are its own unless content is given: the page drops
// a second row with the same checksum.
function pdf(
  name: string,
  content: BlobPart = `%PDF-1.7\n%${name}\n`,
  type = "application/pdf",
): File {
  return new File([content], name, { type });
}

// A PDF that reports the given size without allocating that many bytes.
function pdfOfSize(name: string, size: number): File {
  const file = pdf(name);
  Object.defineProperty(file, "size", { value: size });
  return file;
}

// The file in an upload request's form data.
function uploadedFile(init: RequestInit | undefined): File {
  const file = init?.body instanceof FormData ? init.body.get("file") : null;
  if (!(file instanceof File)) {
    throw new Error("The upload has no file");
  }
  return file;
}

// A fake API. Each file is stored under the checksum "sum-<name>" and its job gets the ID
// "job-<name>"; a job for any other checksum gets the ID "job-<checksum>". upload and start
// can answer differently for a file. maxUploadBytes is the limit GET /api/upload-limits
// reports, and documents the PDFs GET /api/documents lists.
function stubApi({
  upload = () => undefined,
  start = () => undefined,
  maxUploadBytes = DEFAULT_MAX_UPLOAD_BYTES,
  documents = [],
}: {
  upload?: (file: File) => Response | undefined | Promise<Response>;
  start?: (name: string) => Response | undefined;
  maxUploadBytes?: number;
  documents?: DocumentMetadataResponse[] | Response | Promise<Response>;
} = {}): Mock<typeof fetch> {
  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    // Like the real fetch: an aborted request is never sent.
    if (init?.signal?.aborted) {
      throw new DOMException("The operation was aborted.", "AbortError");
    }
    const path = String(input);
    if (path === "/api/upload-limits") {
      return Response.json({ max_upload_bytes: maxUploadBytes });
    }
    if (path.startsWith("/api/jobs/")) {
      return new Response(null, { status: 404 });
    }
    if (path === "/api/documents" && init?.method !== "POST") {
      return Array.isArray(documents) ? Response.json(documents) : documents;
    }
    const patch = /^\/api\/documents\/([^/]+)$/.exec(path);
    if (patch?.[1] !== undefined && init?.method === "PATCH") {
      const stored = Array.isArray(documents) ? documents : [];
      const document = stored.find((item) => item.checksum === patch[1]);
      const { title } = JSON.parse(String(init.body)) as { title: string | null };
      return document === undefined
        ? errorBody(404, "document_not_found", "Document not found.")
        : Response.json({ ...document, title });
    }
    if (path === "/api/documents") {
      const file = uploadedFile(init);
      return (
        upload(file) ??
        Response.json(
          {
            checksum: `sum-${file.name}`,
            upload_time: "2026-11-05T12:00:00Z",
            size_bytes: file.size,
          },
          { status: 201 },
        )
      );
    }
    const match = /^\/api\/documents\/([^/]+)\/jobs$/.exec(path);
    if (match?.[1] !== undefined) {
      const checksum = decodeURIComponent(match[1]);
      const name = checksum.startsWith("sum-") ? checksum.slice("sum-".length) : checksum;
      return (
        start(name) ?? Response.json({ job_id: `job-${name}`, status: "queued" }, { status: 202 })
      );
    }
    throw new Error(`Unexpected request to ${path}`);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

// An upload, not the list of stored PDFs the page asks for when it opens.
function isUpload([path, init]: Parameters<typeof fetch>): boolean {
  return path === "/api/documents" && init?.method === "POST";
}

// The names of the files the page uploaded, in order.
function uploadedNames(fetchMock: Mock<typeof fetch>): string[] {
  return fetchMock.mock.calls.filter(isUpload).map(([, init]) => uploadedFile(init).name);
}

function errorBody(status: number, code: string, message: string): Response {
  return Response.json({ detail: { code, message } }, { status });
}

function renderPage(): ReturnType<typeof createMemoryRouter> {
  const router = createMemoryRouter(routes, { initialEntries: ["/jobs/new"] });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  );
  return router;
}

function chooseFiles(...files: File[]): void {
  fireEvent.change(screen.getByLabelText("Add PDF files"), { target: { files } });
}

function dropFiles(...files: File[]): void {
  const zone = screen.getByText(/or drop them here/).parentElement as HTMLElement;
  fireEvent.drop(zone, { dataTransfer: { files } });
}

// The names in the file list, in order.
function fileNames(): string[] {
  const list = screen.queryByRole("list", { name: "Files" });
  if (list === null) {
    return [];
  }
  return within(list)
    .getAllByRole("listitem")
    .map((item) => item.querySelector(".job-file-name")?.textContent ?? "");
}

// Presses Start once the page has checked the files: Start waits for the stored PDFs and for
// each file's hash.
async function pressStart(): Promise<void> {
  const button = (await screen.findByRole("button", { name: "Start jobs" })) as HTMLButtonElement;
  await waitFor(() => expect(button.disabled).toBe(false));
  fireEvent.click(button);
}

// Presses Start and waits until every file has a result.
async function startJobs(): Promise<void> {
  await pressStart();
  await screen.findByText(/files started a job\.$/);
}

// The status shown next to a file in the list.
function statusOf(name: string): HTMLElement {
  const item = within(screen.getByRole("list", { name: "Files" }))
    .getAllByRole("listitem")
    .find((li) => li.querySelector(".job-file-name")?.textContent === name);
  if (item === undefined) {
    throw new Error(`No file named ${name} in the list`);
  }
  return item;
}

describe("StartJobPage", () => {
  it("sends each file's own title and leaves untitled files without a title", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"), pdf("c.pdf"));
    const titleA = screen.getByRole("textbox", { name: "Title for a.pdf" }) as HTMLInputElement;
    expect(titleA.value).toBe("");
    expect(titleA.maxLength).toBe(500);
    expect(titleA.form).toBe(document.getElementById("start-job-form"));
    fireEvent.change(titleA, { target: { value: 'Darwin\'s "paper"' } });
    fireEvent.change(screen.getByRole("textbox", { name: "Title for b.pdf" }), {
      target: { value: "Another paper" },
    });
    await startJobs();
    const uploads = fetchMock.mock.calls
      .filter(isUpload)
      .map(([, init]) => [
        uploadedFile(init).name,
        init?.body instanceof FormData ? init.body.get("title") : undefined,
      ]);
    expect(uploads).toEqual([
      ["a.pdf", 'Darwin\'s "paper"'],
      ["b.pdf", "Another paper"],
      ["c.pdf", null],
    ]);
  });

  it("keeps a file's title when another row is removed and new files are added", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"));
    fireEvent.change(screen.getByRole("textbox", { name: "Title for b.pdf" }), {
      target: { value: "Keep this title" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Remove a.pdf" }));
    chooseFiles(pdf("c.pdf"));
    expect(
      (screen.getByRole("textbox", { name: "Title for c.pdf" }) as HTMLInputElement).value,
    ).toBe("");
    await startJobs();
    const upload = fetchMock.mock.calls.find(isUpload);
    const body = upload?.[1]?.body;
    expect(body instanceof FormData ? body.get("title") : undefined).toBe("Keep this title");
    expect(uploadedNames(fetchMock)).toEqual(["b.pdf", "c.pdf"]);
  });

  it("starts a job for each file and links to it", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"));
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "b.pdf"]);
    const link = within(statusOf("a.pdf")).getByRole("link", { name: "job-a.pdf" });
    expect(link.getAttribute("href")).toBe("/jobs/job-a.pdf");
    expect(within(statusOf("b.pdf")).getByRole("link").textContent).toBe("job-b.pdf");
    expect(screen.getByRole("status").textContent).toBe("2 of 2 files started a job.");
  });

  it("opens the job page from the link", async () => {
    stubApi();
    const router = renderPage();
    chooseFiles(pdf("a.pdf"));
    await startJobs();
    fireEvent.click(screen.getByRole("link", { name: "job-a.pdf" }));
    expect(router.state.location.pathname).toBe("/jobs/job-a.pdf");
  });

  it("sends mineru parser and the chosen extractor", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"));
    fireEvent.change(screen.getByRole("textbox", { name: "Title for a.pdf" }), {
      target: { value: "Sample paper" },
    });
    await startJobs();
    const uploadCall = fetchMock.mock.calls.find(isUpload);
    const body = uploadCall?.[1]?.body;
    expect(body instanceof FormData ? body.get("title") : undefined).toBe("Sample paper");
    const startCall = fetchMock.mock.calls.find(([path]) => String(path).endsWith("/jobs"));
    expect(JSON.parse(String(startCall?.[1]?.body))).toEqual({
      parser: "mineru",
      extractor: "default",
    });
  });

  it("uses the Default extractor unless another is chosen", () => {
    renderPage();
    expect(
      (
        within(screen.getByRole("group", { name: "Extractor" })).getByLabelText(
          "Default",
        ) as HTMLInputElement
      ).checked,
    ).toBe(true);
    expect(screen.queryByRole("group", { name: "Parser" })).toBeNull();
  });

  it("shows each file's size in the list", () => {
    stubApi();
    renderPage();
    chooseFiles(pdfOfSize("small.pdf", 300 * 1024), pdfOfSize("big.pdf", 5.5 * 1024 * 1024));
    const sizes = within(screen.getByRole("list", { name: "Files" }))
      .getAllByRole("listitem")
      .map((li) => li.querySelector(".job-file-size")?.textContent);
    expect(sizes).toEqual(["300 KiB", "5.5 MiB"]);
  });

  it("does not send files the browser refuses, and sends the others", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(
      pdf("notes.txt", "%PDF-1.7", "text/plain"),
      pdf("empty.pdf", ""),
      pdf("good.pdf"),
      pdfOfSize("huge.pdf", DEFAULT_MAX_UPLOAD_BYTES + 1),
      pdf("fake.pdf", "<html></html>"),
    );
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["good.pdf"]);
    expect(statusOf("notes.txt").textContent).toContain(NOT_PDF);
    expect(statusOf("empty.pdf").textContent).toContain("The file is empty.");
    expect(statusOf("huge.pdf").textContent).toContain(tooLarge(DEFAULT_MAX_UPLOAD_BYTES));
    expect(statusOf("fake.pdf").textContent).toContain(NO_PDF_HEADER);
    expect(within(statusOf("good.pdf")).getByRole("link").textContent).toBe("job-good.pdf");
    expect(screen.getByRole("status").textContent).toBe("1 of 5 files started a job.");
  });

  it("shows the API's message for each file that fails, and starts the others", async () => {
    stubApi({
      upload: (file) =>
        file.name === "bad-upload.pdf"
          ? errorBody(503, "storage_unavailable", "Storage is unavailable")
          : undefined,
      start: (name) =>
        name === "bad-start.pdf"
          ? errorBody(503, "queue_unavailable", "Job queue is unavailable")
          : undefined,
    });
    renderPage();
    chooseFiles(pdf("bad-upload.pdf"), pdf("good.pdf"), pdf("bad-start.pdf"));
    await startJobs();
    expect(statusOf("bad-upload.pdf").textContent).toContain("Storage is unavailable");
    expect(statusOf("bad-start.pdf").textContent).toContain("Job queue is unavailable");
    expect(within(statusOf("good.pdf")).getByRole("link").textContent).toBe("job-good.pdf");
    expect(screen.getByRole("status").textContent).toBe("1 of 3 files started a job.");
  });

  it("says the file is over 20 MiB for a 413 with a plain-text body", async () => {
    stubApi({
      upload: () =>
        new Response("Request Entity Too Large", {
          status: 413,
          headers: { "Content-Type": "text/plain" },
        }),
    });
    renderPage();
    chooseFiles(pdf("a.pdf"));
    await startJobs();
    expect(statusOf("a.pdf").textContent).toContain(tooLarge(DEFAULT_MAX_UPLOAD_BYTES));
  });

  it("says the API could not be reached when the request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    renderPage();
    chooseFiles(pdf("a.pdf"));
    await startJobs();
    expect(statusOf("a.pdf").textContent).toContain("The API could not be reached.");
  });

  it("takes files dropped on the page", async () => {
    const fetchMock = stubApi();
    renderPage();
    const zone = screen.getByText(/or drop them here/).parentElement as HTMLElement;
    fireEvent.drop(zone, { dataTransfer: { files: [pdf("a.pdf"), pdf("b.pdf")] } });
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "b.pdf"]);
  });

  it("cannot start jobs before files are chosen, or again for the same files", async () => {
    stubApi();
    renderPage();
    const button = screen.getByRole("button", { name: "Start jobs" }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    chooseFiles(pdf("a.pdf"));
    await waitFor(() => expect(button.disabled).toBe(false));
    await startJobs();
    expect(button.disabled).toBe(true);
  });

  it("uses the upload limit the API reports", async () => {
    const oneMiB = 1024 * 1024;
    const fetchMock = stubApi({ maxUploadBytes: oneMiB });
    renderPage();
    await screen.findByText(/Up to 10 PDFs, 1 MiB each\./);
    chooseFiles(pdfOfSize("big.pdf", oneMiB + 1), pdf("small.pdf"));
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["small.pdf"]);
    expect(statusOf("big.pdf").textContent).toContain("The file is over 1 MiB.");
  });

  it("keeps the default limit when the API does not report one", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn<typeof fetch>(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    renderPage();
    expect(screen.getByText(/or drop them here/).textContent).toContain(
      "Up to 10 PDFs, 20 MiB each.",
    );
  });

  it("stops the batch when the API refuses the key", async () => {
    const fetchMock = stubApi({
      upload: () => errorBody(401, "unauthorized", "Invalid or missing API key"),
    });
    renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"), pdf("c.pdf"));
    await pressStart();
    // The key is forgotten, so the key screen replaces the page.
    await waitFor(() => expect(screen.queryByRole("list", { name: "Files" })).toBeNull());
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf"]);
  });

  it("stops the batch when the page is left", async () => {
    let answer: (response: Response) => void = () => {};
    const fetchMock = stubApi({
      upload: () =>
        new Promise<Response>((resolve) => {
          answer = resolve;
        }),
    });
    const router = renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"));
    await pressStart();
    await waitFor(() => expect(uploadedNames(fetchMock)).toEqual(["a.pdf"]));
    await act(() => router.navigate("/"));
    answer(
      Response.json(
        { checksum: "sum-a.pdf", upload_time: "2026-11-05T12:00:00Z", size_bytes: 9 },
        { status: 201 },
      ),
    );
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf"]);
    // An aborted request is never sent, so only the ones that were not aborted count.
    const jobStarts = fetchMock.mock.calls.filter(
      ([path, init]) =>
        String(path).endsWith("/jobs") && init?.method === "POST" && !init.signal?.aborted,
    );
    expect(jobStarts).toEqual([]);
  });

  it("shows a file that cannot be read, sends the rest and releases the form", async () => {
    const fetchMock = stubApi();
    renderPage();
    const unreadable = pdf("gone.pdf");
    unreadable.slice = () =>
      ({
        text: () => Promise.reject(new DOMException("changed", "NotReadableError")),
      }) as unknown as Blob;
    chooseFiles(unreadable, pdf("good.pdf"));
    await startJobs();
    expect(statusOf("gone.pdf").textContent).toContain("The file cannot be read.");
    expect(uploadedNames(fetchMock)).toEqual(["good.pdf"]);
    expect(screen.getByRole("button", { name: "Start jobs" })).toBeTruthy();
  });

  it("adds a second pick to the list instead of replacing the first", async () => {
    const fetchMock = stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"));
    chooseFiles(pdf("b.pdf"), pdf("c.pdf"));
    expect(fileNames()).toEqual(["a.pdf", "b.pdf", "c.pdf"]);
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "b.pdf", "c.pdf"]);
    expect(screen.getByRole("status").textContent).toBe("3 of 3 files started a job.");
  });

  it("adds dropped files after the picked ones", () => {
    stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"));
    dropFiles(pdf("b.pdf"));
    expect(fileNames()).toEqual(["a.pdf", "b.pdf"]);
  });

  it("does not add a file that is already in the list, and says so", () => {
    stubApi();
    renderPage();
    const a = pdf("a.pdf");
    chooseFiles(a);
    chooseFiles(a, pdf("b.pdf"));
    expect(fileNames()).toEqual(["a.pdf", "b.pdf"]);
    expect(screen.getByText("a.pdf is already in the list.")).toBeDefined();
  });

  it("adds a file with the same name when it is a different file", () => {
    stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf", "%PDF-1.7\n"));
    chooseFiles(pdf("a.pdf", "%PDF-1.7\nmore"));
    expect(fileNames()).toEqual(["a.pdf", "a.pdf"]);
  });

  it("removes a file before it is sent, and can add it again", async () => {
    const fetchMock = stubApi();
    renderPage();
    const b = pdf("b.pdf");
    chooseFiles(pdf("a.pdf"), b, pdf("c.pdf"));
    fireEvent.click(screen.getByRole("button", { name: "Remove b.pdf" }));
    expect(fileNames()).toEqual(["a.pdf", "c.pdf"]);
    // Focus moves to the next file's button, so a keyboard user can go on removing.
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Remove c.pdf" }));
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "c.pdf"]);
    chooseFiles(b);
    expect(fileNames()).toEqual(["a.pdf", "c.pdf", "b.pdf"]);
  });

  it("moves focus to the file input when the last unsent file is removed", () => {
    stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"));
    fireEvent.click(screen.getByRole("button", { name: "Remove a.pdf" }));
    expect(screen.queryByRole("list", { name: "Files" })).toBeNull();
    expect(document.activeElement).toBe(screen.getByLabelText("Add PDF files"));
  });

  it("empties the list with Clear list", () => {
    stubApi();
    renderPage();
    const clear = screen.getByRole("button", { name: "Clear list" }) as HTMLButtonElement;
    expect(clear.disabled).toBe(true);
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"));
    fireEvent.click(clear);
    expect(screen.queryByRole("list", { name: "Files" })).toBeNull();
    expect(clear.disabled).toBe(true);
  });

  it("keeps at most 10 unsent files and says how many were left out", async () => {
    const fetchMock = stubApi();
    renderPage();
    const twelve = Array.from({ length: 12 }, (_, i) => pdf(`f${i + 1}.pdf`));
    chooseFiles(...twelve);
    expect(fileNames()).toHaveLength(MAX_FILES_PER_BATCH);
    expect(screen.getByText("2 files not added: up to 10 PDFs can wait to be sent.")).toBeDefined();
    chooseFiles(pdf("late.pdf"));
    expect(fileNames()).toHaveLength(MAX_FILES_PER_BATCH);
    // Sent files do not count: after the batch, there is room again.
    await startJobs();
    expect(uploadedNames(fetchMock)).toHaveLength(MAX_FILES_PER_BATCH);
    chooseFiles(pdf("late.pdf"));
    expect(fileNames()).toHaveLength(MAX_FILES_PER_BATCH + 1);
  });

  it("sends only the new files in a second batch", async () => {
    const fetchMock = stubApi();
    renderPage();
    const a = pdf("a.pdf");
    chooseFiles(a);
    await startJobs();
    chooseFiles(pdf("b.pdf"));
    expect(within(statusOf("a.pdf")).getByRole("link").textContent).toBe("job-a.pdf");
    expect(statusOf("b.pdf").textContent).toContain("Not sent yet");
    // The started file has no Remove button, and cannot be added again.
    expect(screen.queryByRole("button", { name: "Remove a.pdf" })).toBeNull();
    chooseFiles(a);
    expect(fileNames()).toEqual(["a.pdf", "b.pdf"]);
    expect(screen.getByText("a.pdf is already in the list.")).toBeDefined();
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "b.pdf"]);
    expect(screen.getByRole("status").textContent).toBe("2 of 2 files started a job.");
  });

  it("adds a file again whose upload failed, copying its title to the new row", async () => {
    let reachable = false;
    const fetchMock = stubApi({
      upload: () =>
        reachable ? undefined : errorBody(503, "storage_unavailable", "Storage is down"),
    });
    renderPage();
    const a = pdf("a.pdf");
    chooseFiles(a);
    fireEvent.change(screen.getByRole("textbox", { name: "Title for a.pdf" }), {
      target: { value: "Darwin's paper" },
    });
    await startJobs();
    reachable = true;
    chooseFiles(a);
    const titleInputs = screen.getAllByRole("textbox", {
      name: "Title for a.pdf",
    }) as HTMLInputElement[];
    expect(titleInputs).toHaveLength(2);
    expect(titleInputs[1]?.value).toBe("Darwin's paper");
    await startJobs();
    expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "a.pdf"]);
    const uploadTitles = fetchMock.mock.calls
      .filter(isUpload)
      .map(([, init]) => (init?.body instanceof FormData ? init.body.get("title") : null));
    expect(uploadTitles).toEqual(["Darwin's paper", "Darwin's paper"]);
    expect(screen.getByRole("status").textContent).toBe("1 of 2 files started a job.");
  });

  it("explains title scope on the start page and links it with aria-describedby", () => {
    stubApi();
    renderPage();
    chooseFiles(pdf("a.pdf"));
    const help = screen.getByText(
      "The title applies to every job of a PDF. Leave it blank to keep a stored PDF’s title or use the filename.",
    );
    expect(help.id).toBe("start-title-help");
    const title = screen.getByRole("textbox", { name: "Title for a.pdf" });
    expect(title.getAttribute("aria-describedby")).toBe("start-title-help");
  });

  it("blocks file drops on window without preventing non-file drags such as text", () => {
    stubApi();
    renderPage();
    const fileDrag = new Event("dragover", { cancelable: true });
    Object.defineProperty(fileDrag, "dataTransfer", { value: { types: ["Files"] } });
    window.dispatchEvent(fileDrag);
    expect(fileDrag.defaultPrevented).toBe(true);

    const fileDrop = new Event("drop", { cancelable: true });
    Object.defineProperty(fileDrop, "dataTransfer", { value: { types: ["Files"] } });
    window.dispatchEvent(fileDrop);
    expect(fileDrop.defaultPrevented).toBe(true);

    const textDrag = new Event("dragover", { cancelable: true });
    Object.defineProperty(textDrag, "dataTransfer", { value: { types: ["text/plain"] } });
    window.dispatchEvent(textDrag);
    expect(textDrag.defaultPrevented).toBe(false);

    const textDrop = new Event("drop", { cancelable: true });
    Object.defineProperty(textDrop, "dataTransfer", { value: { types: ["text/plain"] } });
    window.dispatchEvent(textDrop);
    expect(textDrop.defaultPrevented).toBe(false);
  });

  it("does not change the list while a batch is running", async () => {
    let answer: (response: Response) => void = () => {};
    stubApi({
      upload: () =>
        new Promise<Response>((resolve) => {
          answer = resolve;
        }),
    });
    renderPage();
    chooseFiles(pdf("a.pdf"), pdf("b.pdf"));
    await pressStart();
    await waitFor(() => expect(statusOf("a.pdf").textContent).toContain("Sending"));
    // The fieldset disables it, which the property does not show but :disabled does.
    expect(screen.getByLabelText("Add PDF files").matches(":disabled")).toBe(true);
    for (const title of screen.getAllByRole("textbox")) {
      expect(title.matches(":disabled")).toBe(true);
    }
    expect((screen.getByRole("button", { name: "Clear list" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect(
      (screen.getByRole("button", { name: "Remove b.pdf" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    dropFiles(pdf("c.pdf"));
    expect(fileNames()).toEqual(["a.pdf", "b.pdf"]);
    await act(async () =>
      answer(
        Response.json(
          { checksum: "sum-a.pdf", upload_time: "2026-11-05T12:00:00Z", size_bytes: 9 },
          { status: 201 },
        ),
      ),
    );
  });

  describe("PDFs already in BioParser", () => {
    // The bytes of the stored PDF in these tests, unless one is given other content.
    const STORED = "%PDF-1.7\n";

    // A stored PDF with the checksum of the given content, as GET /api/documents lists it.
    async function storedPdf(
      fields: Partial<DocumentMetadataResponse> & { content?: string } = {},
    ): Promise<DocumentMetadataResponse> {
      const { content = STORED, ...rest } = fields;
      return {
        checksum: (await sha256Hex(new Blob([content]))) ?? "",
        display_name: "original.pdf",
        title: "Body sizes of voles",
        upload_time: "2026-11-01T12:00:00Z",
        size_bytes: content.length,
        ...rest,
      };
    }

    function jobStarts(fetchMock: Mock<typeof fetch>): string[] {
      return fetchMock.mock.calls
        .filter(([path, init]) => String(path).endsWith("/jobs") && init?.method === "POST")
        .map(([path]) => String(path));
    }

    it("marks a file the API already has with its current name, whatever the filename", async () => {
      stubApi({ documents: [await storedPdf()] });
      renderPage();
      await screen.findByLabelText("Or add a PDF already in BioParser");
      chooseFiles(pdf("renamed-copy.pdf", STORED));
      const note = await screen.findByText(/Already in BioParser as “Body sizes of voles”/);
      expect(note.textContent).toContain("A new title renames this PDF for all of its jobs.");
      const title = screen.getByRole("textbox", {
        name: "Title for renamed-copy.pdf",
      }) as HTMLInputElement;
      expect(title.placeholder).toBe("Body sizes of voles");
      expect(title.getAttribute("aria-describedby")).toBe(`${note.id} start-title-help`);
    });

    it("uses the filename when the stored PDF has no title", async () => {
      stubApi({ documents: [await storedPdf({ title: null })] });
      renderPage();
      await screen.findByLabelText("Or add a PDF already in BioParser");
      chooseFiles(pdf("a.pdf", STORED));
      expect(await screen.findByText(/Already in BioParser as “original\.pdf”/)).toBeTruthy();
    });

    it("marks only the file the API has, and no file once it is sent", async () => {
      const fetchMock = stubApi({ documents: [await storedPdf({ content: "%PDF-other" })] });
      renderPage();
      await screen.findByLabelText("Or add a PDF already in BioParser");
      chooseFiles(pdf("new.pdf"), pdf("copy.pdf", "%PDF-other"));
      await screen.findByText(/Already in BioParser/);
      // Both files were hashed: only the copy is marked.
      expect(screen.getAllByText(/Already in BioParser/)).toHaveLength(1);
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["new.pdf", "copy.pdf"]);
      expect(screen.queryByText(/Already in BioParser/)).toBeNull();
    });

    it("starts a job from a stored PDF without uploading it", async () => {
      const document = await storedPdf();
      const fetchMock = stubApi({ documents: [document] });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      expect(
        within(picker)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["Choose a PDF…", "Body sizes of voles (1 KiB, original.pdf)"]);
      const add = screen.getByRole("button", { name: "Add to list" }) as HTMLButtonElement;
      expect(add.disabled).toBe(true);
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(add);
      expect(fileNames()).toEqual(["Body sizes of voles"]);
      expect(screen.getByText(/Already in BioParser as “Body sizes of voles”/)).toBeTruthy();
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual([]);
      expect(jobStarts(fetchMock)).toEqual([`/api/documents/${document.checksum}/jobs`]);
      expect(screen.getByRole("link", { name: `job-${document.checksum}` })).toBeTruthy();
    });

    it("renames a stored PDF before starting its job when a title is given", async () => {
      const document = await storedPdf();
      const fetchMock = stubApi({ documents: [document] });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      fireEvent.change(screen.getByRole("textbox", { name: "Title for Body sizes of voles" }), {
        target: { value: "Vole sizes" },
      });
      await startJobs();
      const calls = fetchMock.mock.calls
        .filter(([path]) => String(path).startsWith(`/api/documents/${document.checksum}`))
        .map(([path, init]) => [init?.method, String(path), init?.body]);
      expect(calls).toEqual([
        ["PATCH", `/api/documents/${document.checksum}`, JSON.stringify({ title: "Vole sizes" })],
        ["POST", `/api/documents/${document.checksum}/jobs`, expect.any(String)],
      ]);
      // The picker shows the new name.
      expect(
        within(picker)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toContain("Vole sizes (1 KiB, original.pdf)");
    });

    it("does not add a stored PDF that is already in the list, and says so", async () => {
      const document = await storedPdf();
      stubApi({ documents: [document] });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      for (let i = 0; i < 2; i++) {
        fireEvent.change(picker, { target: { value: document.checksum } });
        fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      }
      expect(fileNames()).toEqual(["Body sizes of voles"]);
      expect(screen.getByText("Body sizes of voles is already in the list.")).toBeTruthy();
    });

    it("waits for the stored PDFs before a title can be sent", async () => {
      let answer: (response: Response) => void = () => {};
      const document = await storedPdf();
      const fetchMock = stubApi({
        documents: new Promise<Response>((resolve) => {
          answer = resolve;
        }),
      });
      renderPage();
      chooseFiles(pdf("copy.pdf", STORED));
      fireEvent.change(screen.getByRole("textbox", { name: "Title for copy.pdf" }), {
        target: { value: "New name" },
      });
      // The file is hashed, but the page cannot tell yet that the API has it.
      const button = (await screen.findByRole("button", {
        name: "Checking files…",
      })) as HTMLButtonElement;
      await new Promise((resolve) => setTimeout(resolve, 0));
      expect(button.disabled).toBe(true);
      expect(button.textContent).toBe("Checking files…");
      fireEvent.click(button);
      expect(uploadedNames(fetchMock)).toEqual([]);
      await act(async () => answer(Response.json([document])));
      expect(await screen.findByText(/Already in BioParser as “Body sizes of voles”/)).toBeTruthy();
      expect(button.textContent).toBe("Start jobs");
      expect(button.disabled).toBe(false);
    });

    it("waits for each file's hash before Start can be pressed", async () => {
      // Hashed before the browser's hashing is held back below.
      const document = await storedPdf();
      let release: (() => void) | undefined;
      const { subtle } = globalThis.crypto;
      vi.stubGlobal("crypto", {
        subtle: {
          digest: async (algorithm: AlgorithmIdentifier, data: BufferSource) => {
            await new Promise<void>((resolve) => {
              release = resolve;
            });
            return subtle.digest(algorithm, data);
          },
        },
      });
      stubApi({ documents: [document] });
      renderPage();
      await screen.findByLabelText("Or add a PDF already in BioParser");
      chooseFiles(pdf("copy.pdf", STORED));
      const button = screen.getByRole("button", { name: "Checking files…" }) as HTMLButtonElement;
      await waitFor(() => expect(release).toBeDefined());
      expect(button.disabled).toBe(true);
      await act(async () => release?.());
      expect(await screen.findByText(/Already in BioParser/)).toBeTruthy();
      await waitFor(() => expect(button.disabled).toBe(false));
      expect(button.textContent).toBe("Start jobs");
    });

    it("drops a picked file that is the same PDF as a stored one in the list", async () => {
      const document = await storedPdf();
      const fetchMock = stubApi({ documents: [document] });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      chooseFiles(pdf("copy.pdf", STORED), pdf("other.pdf"));
      expect(
        await screen.findByText(
          "copy.pdf not added: it is the same PDF as Body sizes of voles, already in the list.",
        ),
      ).toBeTruthy();
      expect(fileNames()).toEqual(["Body sizes of voles", "other.pdf"]);
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["other.pdf"]);
      expect(jobStarts(fetchMock)).toEqual([
        `/api/documents/${document.checksum}/jobs`,
        "/api/documents/sum-other.pdf/jobs",
      ]);
    });

    it("drops a stored PDF picked after the same PDF was added as a file", async () => {
      const document = await storedPdf();
      stubApi({ documents: [document] });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      chooseFiles(pdf("copy.pdf", STORED));
      // Picked before or after the file's hash comes back: either way only the file stays.
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      await waitFor(() => expect(fileNames()).toEqual(["copy.pdf"]));
      expect(
        screen.getByText(/^Body sizes of voles (is already in the list|not added)/),
      ).toBeTruthy();
    });

    it("keeps one of two files with the same bytes under different names", async () => {
      const fetchMock = stubApi();
      renderPage();
      chooseFiles(pdf("a.pdf", "%PDF-same"), pdf("b.pdf", "%PDF-same"), pdf("c.pdf"));
      expect(
        await screen.findByText(
          "b.pdf not added: it is the same PDF as a.pdf, already in the list.",
        ),
      ).toBeTruthy();
      expect(fileNames()).toEqual(["a.pdf", "c.pdf"]);
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "c.pdf"]);
    });

    it("keeps both files when the browser cannot hash them", async () => {
      vi.stubGlobal("crypto", {});
      const fetchMock = stubApi();
      renderPage();
      chooseFiles(pdf("a.pdf", "%PDF-same"), pdf("b.pdf", "%PDF-same"));
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "b.pdf"]);
    });

    it("can add the same PDF again under another name after its upload failed", async () => {
      let reachable = false;
      const fetchMock = stubApi({
        upload: () =>
          reachable ? undefined : errorBody(503, "storage_unavailable", "Storage is down"),
      });
      renderPage();
      chooseFiles(pdf("a.pdf", "%PDF-same"));
      await startJobs();
      reachable = true;
      chooseFiles(pdf("a-again.pdf", "%PDF-same"));
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["a.pdf", "a-again.pdf"]);
      expect(fileNames()).toEqual(["a.pdf", "a-again.pdf"]);
    });

    it("copies the title when re-adding a stored PDF whose previous row failed", async () => {
      const document = await storedPdf();
      let fail = true;
      stubApi({
        documents: [document],
        start: () => (fail ? errorBody(503, "queue_unavailable", "Queue is down") : undefined),
      });
      renderPage();
      const picker = await screen.findByLabelText("Or add a PDF already in BioParser");
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      fireEvent.change(screen.getByRole("textbox", { name: "Title for Body sizes of voles" }), {
        target: { value: "Retry stored title" },
      });
      await startJobs();

      fail = false;
      fireEvent.change(picker, { target: { value: document.checksum } });
      fireEvent.click(screen.getByRole("button", { name: "Add to list" }));
      const retried = screen.getByRole("textbox", {
        name: "Title for Retry stored title",
      }) as HTMLInputElement;
      expect(retried.value).toBe("Retry stored title");
    });

    it("hides the picker when the API has no PDFs", async () => {
      const fetchMock = stubApi();
      renderPage();
      await waitFor(() =>
        expect(fetchMock.mock.calls.some(([path]) => path === "/api/documents")).toBe(true),
      );
      expect(screen.queryByLabelText("Or add a PDF already in BioParser")).toBeNull();
    });

    it("says when the stored PDFs cannot be loaded, and still sends files", async () => {
      const fetchMock = stubApi({
        documents: errorBody(503, "database_unavailable", "Database unavailable"),
      });
      renderPage();
      expect(
        await screen.findByText("The PDFs already in BioParser could not be loaded."),
      ).toBeTruthy();
      chooseFiles(pdf("a.pdf"));
      await startJobs();
      expect(uploadedNames(fetchMock)).toEqual(["a.pdf"]);
    });

    it("does not read arrayBuffer to hash oversized or non-PDF files on drop", async () => {
      stubApi();
      renderPage();
      const huge = new File(["%PDF-1.4"], "huge.pdf", { type: "application/pdf" });
      Object.defineProperty(huge, "size", { value: 25 * 1024 * 1024 });
      const arrayBufferSpy = vi.spyOn(huge, "arrayBuffer");
      const notPdf = new File(["hello"], "notes.txt", { type: "text/plain" });
      const notPdfSpy = vi.spyOn(notPdf, "arrayBuffer");
      chooseFiles(huge, notPdf);
      await waitFor(() => expect(fileNames()).toEqual(["huge.pdf", "notes.txt"]));
      await new Promise((resolve) => setTimeout(resolve, 20));
      expect(arrayBufferSpy).not.toHaveBeenCalled();
      expect(notPdfSpy).not.toHaveBeenCalled();
    });
  });
});
