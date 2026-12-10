import type { Observation } from "../api/client";
import { ETS_COLUMNS } from "./etsColumns";
import type { EtsColumn } from "./fieldLabels";

export type DataColumn = Exclude<EtsColumn, "warnings">;

export function isDataColumn(column: string): column is DataColumn {
  return column !== "warnings" && column in OBSERVATION_KEYS_FOR_COLUMN;
}

// Per ETS column: which observation properties can ground it on the PDF (derived first, then
// verbatim fallback). The results row shows the ETS cell value; a field is clickable when any
// listed key has a citation. A click sends the ETS column id to the inspector, which uses the
// same keys (via targetFieldsForColumn) to pick a Target on the PDF.
export const OBSERVATION_KEYS_FOR_COLUMN = {
  traitID: [],
  traitName: ["traitCode"],
  verbatimTraitName: ["verbatimTraitName"],
  scientificName: ["scientificName", "verbatimScientificName"],
  verbatimScientificName: ["verbatimScientificName"],
  taxonID: [],
  traitValue: ["traitValue", "verbatimTraitValue"],
  verbatimTraitValue: ["verbatimTraitValue"],
  traitUnit: ["traitUnit", "verbatimTraitUnit"],
  verbatimTraitUnit: ["verbatimTraitUnit"],
  taxonRank: [],
  kingdom: ["kingdom"],
  phylum: ["phylum"],
  class: ["taxonClass"],
  order: ["order"],
  family: ["family"],
  genus: ["genus"],
  sex: ["sex"],
  lifeStage: ["lifeStage"],
  age: ["age"],
  morphotype: ["morphotype"],
  basisOfRecord: ["basisOfRecord"],
  basisOfRecordDescription: ["basisOfRecordDescription"],
  measurementMethod: ["measurementMethod"],
  measurementResolution: ["measurementResolution"],
  measurementRemarks: ["measurementRemarks"],
  measurementDeterminedBy: ["measurementDeterminedBy"],
  measurementDeterminedDate: ["measurementDeterminedDate"],
  aggregateMeasure: ["aggregateMeasure"],
  statisticalMethod: ["statisticalMethod"],
  individualCount: ["individualCount"],
  dispersion: ["dispersion"],
  measurementValue_min: ["measurementValueMin"],
  measurementValue_max: ["measurementValueMax"],
  measurementAccuracy: ["measurementAccuracy"],
  measurementID: [],
  occurrenceID: ["occurrenceID"],
  references: ["references"],
  eventID: ["eventID"],
  preparations: ["preparations"],
  samplingProtocol: ["samplingProtocol"],
  year: ["year"],
  month: ["month"],
  day: ["day"],
  eventDate: ["eventDate"],
  locationID: ["locationID"],
  habitat: ["habitat"],
  decimalLongitude: ["decimalLongitude"],
  decimalLatitude: ["decimalLatitude"],
  elevation: ["elevation"],
  geodeticDatum: ["geodeticDatum"],
  verbatimLocality: ["verbatimLocality"],
  country: ["country"],
  countryCode: ["countryCode"],
  occurrenceRemarks: ["occurrenceRemarks"],
} as const satisfies { [K in DataColumn]: readonly (keyof Observation)[] };

// Primary observation key for each column maps to that ETS column id. Built from
// OBSERVATION_KEYS_FOR_COLUMN so the rename set stays in one place.
type PrimaryObservationKey = Exclude<
  { [C in DataColumn]: (typeof OBSERVATION_KEYS_FOR_COLUMN)[C][0] }[DataColumn],
  undefined
>;

function buildObservationKeyToEtsColumn(): { [K in PrimaryObservationKey]: DataColumn } {
  const out = {} as { [K in PrimaryObservationKey]: DataColumn };
  for (const column of ETS_COLUMNS) {
    if (column === "warnings") {
      continue;
    }
    const primary = OBSERVATION_KEYS_FOR_COLUMN[column][0];
    if (primary !== undefined) {
      out[primary] = column;
    }
  }
  return out;
}

export const OBSERVATION_KEY_TO_ETS_COLUMN = buildObservationKeyToEtsColumn();

export function etsColumnForObservationKey(key: string): DataColumn | string {
  if (key in OBSERVATION_KEY_TO_ETS_COLUMN) {
    return OBSERVATION_KEY_TO_ETS_COLUMN[key as PrimaryObservationKey];
  }
  return key;
}

export function observationKeysForColumn(column: DataColumn): readonly (keyof Observation)[] {
  return OBSERVATION_KEYS_FOR_COLUMN[column] as readonly (keyof Observation)[];
}

export function targetFieldsForColumn(column: DataColumn): readonly string[] {
  const names: string[] = [];
  for (const key of OBSERVATION_KEYS_FOR_COLUMN[column]) {
    const field = etsColumnForObservationKey(key);
    if (!names.includes(field)) {
      names.push(field);
    }
  }
  return names;
}
