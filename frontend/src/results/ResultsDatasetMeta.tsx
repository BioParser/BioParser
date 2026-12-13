// Dataset-level ETS fields from GET /api/jobs/{id}/ets. They are not observation rows;
// the CSV export repeats them on every row.

export function ResultsDatasetMeta({
  author,
  bibliographicCitation,
}: {
  author: string;
  bibliographicCitation: string | null;
}) {
  const citation =
    bibliographicCitation === null || bibliographicCitation === "" ? (
      <span className="results-empty">Empty</span>
    ) : (
      bibliographicCitation
    );

  return (
    <section className="results-dataset jobs-scroll" aria-label="Dataset metadata">
      <dl>
        <div className="results-dataset-field">
          <dt>Author</dt>
          <dd>{author}</dd>
        </div>
        <div className="results-dataset-field">
          <dt>Bibliographic citation</dt>
          <dd>{citation}</dd>
        </div>
      </dl>
    </section>
  );
}
