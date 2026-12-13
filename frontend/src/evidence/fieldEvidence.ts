import type { components } from "../api/schema";
import type { EtsColumn } from "../results/fieldLabels";

type Observation = components["schemas"]["Observation"];

// ETS aliases differ from the stored observation. Derived columns have no source field.
const FIELD_KEYS = {
  traitID: null,
  traitName: "traitName",
  verbatimTraitName: "verbatimTraitName",
  scientificName: "scientificName",
  verbatimScientificName: "verbatimScientificName",
  taxonID: null,
  traitValue: "traitValue",
  verbatimTraitValue: "verbatimTraitValue",
  traitUnit: "traitUnit",
  verbatimTraitUnit: "verbatimTraitUnit",
  taxonRank: null,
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
  measurementID: null,
  occurrenceID: "occurrenceID",
  warnings: null,
  references: null,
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
} as const satisfies Record<EtsColumn, keyof Observation | null>;

export type EvidenceField = {
  [Column in EtsColumn]: (typeof FIELD_KEYS)[Column] extends null ? never : Column;
}[EtsColumn];
type Schemas = components["schemas"];
export type FieldEvidence = Schemas["Citation"] | Schemas["Interpretation"] | Schemas["Correction"];

export function parseEvidenceField(field: string | null): EvidenceField | null {
  return field !== null &&
    Object.hasOwn(FIELD_KEYS, field) &&
    FIELD_KEYS[field as EtsColumn] !== null
    ? (field as EvidenceField)
    : null;
}

export function fieldEvidence(observation: Observation, column: string): FieldEvidence | null {
  const field = parseEvidenceField(column);
  return field === null ? null : (observation[FIELD_KEYS[field]] ?? null);
}
