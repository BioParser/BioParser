import { toCsv } from "../results/csv";
import { downloadName } from "../results/fileName";
import { saveFile } from "../results/saveFile";
import { useJobResults } from "../results/useJobResults";
import { Menu } from "./Menu";

export function DownloadIcon() {
  return (
    <svg className="results-expand-icon" viewBox="0 0 16 16" aria-hidden="true">
      <path d="M8 2.25v6.5" />
      <path d="M5.25 6.25 8 9l2.75-2.75" />
      <path d="M3.25 12.75h9.5" />
    </svg>
  );
}

export function DownloadMenu({
  jobId,
  displayName,
}: {
  jobId: string;
  displayName: string | null;
}) {
  const results = useJobResults(jobId);
  const body = results.data;
  return (
    <Menu label="Download" icon={<DownloadIcon />} caret disabled={body === undefined}>
      {(close) => (
        <>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              if (body) {
                const csv = new Blob(
                  [
                    toCsv(body.rows, {
                      bibliographicCitation: body.bibliographicCitation,
                      author: body.author,
                    }),
                  ],
                  { type: "text/csv;charset=utf-8" },
                );
                saveFile(downloadName(displayName, jobId, "csv"), csv);
              }
              close();
            }}
          >
            CSV
          </button>
          <button
            type="button"
            role="menuitem"
            onClick={() => {
              if (body) {
                const json = new Blob([`${JSON.stringify(body, null, 2)}\n`], {
                  type: "application/json",
                });
                saveFile(downloadName(displayName, jobId, "json"), json);
              }
              close();
            }}
          >
            JSON
          </button>
        </>
      )}
    </Menu>
  );
}
