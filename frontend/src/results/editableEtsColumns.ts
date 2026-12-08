import { ETS_COLUMNS } from "./etsColumns.ts";
import type { EtsColumn } from "./fieldLabels.ts";

// Columns a curator may override. measurementID and warnings stay fixed.
export const EDITABLE_ETS_COLUMNS = ETS_COLUMNS.filter(
  (column): column is EtsColumn => column !== "measurementID" && column !== "warnings",
);
