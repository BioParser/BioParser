import type { components } from "../api/schema";
import type { EtsColumn } from "../results/fieldLabels";
import type { Observation } from "./quotation";

// ETS aliases differ from the stored observation. Derived columns have no source field.
const FIELD_KEYS = {
  verbatimTraitName: "verbatimTraitName",
  scientificName: "scientificName",
  verbatimScientificName: "verbatimScientificName",
  traitValue: "traitValue",
  verbatimTraitValue: "verbatimTraitValue",
  traitUnit: "traitUnit",
  verbatimTraitUnit: "verbatimTraitUnit",
  kingdom: "kingdom",
  phylum: "phylum",
  class: "taxonClass",
  order: "order",
  family: "family",
  genus: "genus",
  sex: "sex",
  lifeStage: "lifeStage",
  age: "age",
  morphotype: "morphotype",
  basisOfRecord: "basisOfRecord",
  basisOfRecordDescription: "basisOfRecordDescription",
  measurementMethod: "measurementMethod",
  measurementResolution: "measurementResolution",
  measurementRemarks: "measurementRemarks",
  measurementDeterminedBy: "measurementDeterminedBy",
  measurementDeterminedDate: "measurementDeterminedDate",
  aggregateMeasure: "aggregateMeasure",
  statisticalMethod: "statisticalMethod",
  individualCount: "individualCount",
  dispersion: "dispersion",
  measurementValue_min: "measurementValueMin",
  measurementValue_max: "measurementValueMax",
  measurementAccuracy: "measurementAccuracy",
  occurrenceID: "occurrenceID",
  eventID: "eventID",
  preparations: "preparations",
  samplingProtocol: "samplingProtocol",
  year: "year",
  month: "month",
  day: "day",
  eventDate: "eventDate",
  locationID: "locationID",
  habitat: "habitat",
  decimalLongitude: "decimalLongitude",
  decimalLatitude: "decimalLatitude",
  elevation: "elevation",
  geodeticDatum: "geodeticDatum",
  verbatimLocality: "verbatimLocality",
  country: "country",
  countryCode: "countryCode",
  occurrenceRemarks: "occurrenceRemarks",
} as const satisfies Partial<Record<EtsColumn, keyof Observation>>;

export type EvidenceField = keyof typeof FIELD_KEYS;
type Schemas = components["schemas"];
export type FieldEvidence = Schemas["Citation"] | Schemas["Interpretation"] | Schemas["Correction"];

export function parseEvidenceField(field: string | null): EvidenceField | null {
  return field !== null && Object.hasOwn(FIELD_KEYS, field) ? (field as EvidenceField) : null;
}

export function fieldEvidence(observation: Observation, column: string): FieldEvidence | null {
  const field = parseEvidenceField(column);
  return field === null ? null : (observation[FIELD_KEYS[field]] ?? null);
}
