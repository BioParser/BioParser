import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { ResultsDatasetMeta } from "./ResultsDatasetMeta";

afterEach(cleanup);

describe("ResultsDatasetMeta", () => {
  it("lists author and bibliographic citation", () => {
    const citation = 'Doe, J. (2024) "Mice", J. Zool.';
    render(<ResultsDatasetMeta author='BioParser, "v1"' bibliographicCitation={citation} />);
    const region = screen.getByRole("region", { name: "Dataset metadata" });
    expect(within(region).getByText('BioParser, "v1"')).toBeDefined();
    expect(within(region).getByText(citation)).toBeDefined();
  });

  it("shows a placeholder when bibliographic citation is null", () => {
    render(<ResultsDatasetMeta author="BioParser" bibliographicCitation={null} />);
    const region = screen.getByRole("region", { name: "Dataset metadata" });
    expect(within(region).getByText("Empty")).toBeDefined();
  });
});
