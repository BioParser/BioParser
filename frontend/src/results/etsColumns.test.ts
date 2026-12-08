import { describe, expect, it } from "vitest";
import openapiText from "../../openapi.json?raw";
import { ETS_COLUMNS } from "./etsColumns";
import { ANNOTATION_COLUMNS } from "./fields";

// openapi.json is generated from the API (npm run gen:api) and CI checks it is current.
const openapi = JSON.parse(openapiText) as {
  components: {
    schemas: {
      EtsRow: { properties: Record<string, unknown> };
      EtsRowPatch: {
        properties: { fields: { propertyNames: { enum: string[] } } };
      };
    };
  };
};

describe("ETS_COLUMNS", () => {
  it("lists every EtsRow column in the order the API serializes them", () => {
    expect([...ETS_COLUMNS]).toEqual(Object.keys(openapi.components.schemas.EtsRow.properties));
  });

  it("matches EtsRowPatch editable columns with ANNOTATION_COLUMNS", () => {
    expect([...ANNOTATION_COLUMNS]).toEqual(
      openapi.components.schemas.EtsRowPatch.properties.fields.propertyNames.enum,
    );
  });
});
