# Extraction artifact

The extraction artifact is the file an extractor writes for one parsed paper. It holds the measurements the extractor found, each tied to the text it came from. The ETS adapter ([ets-adapter.md](ets-adapter.md)) reads this file to build the rows a user is shown.

## Principles

- The artifact stores what the paper said. A field is the printed text, or a value read from printed text.
- Observation text is grounded. A citation on an observation always has a range in the parsed text. `bibliographicCitation` is the exception: a plain string with no range.
- The artifact checks shape only. It does not decide whether a measurement is good enough to show. An unresolved name or a unit that cannot be converted is still stored, because it is grounded. The adapter decides what happens to it.
- The artifact does not contain ETS columns that the adapter derives. It does not store the standardized value, the taxon id, or the trait id.
- The artifact is independent of the ETS version. A new ETS version changes the adapter, not stored artifacts.

## The file

One observation is one measurement, which becomes one ETS row. The artifact records the extractor name once for all observations. `extractor_version` must match the version for that extractor in `bioparser.extractor_names` (the worker enforces this).

```json
{
  "schema_version": "<n>",
  "extractor": "default",
  "extractor_version": "<n>",
  "bibliographicCitation": null,
  "observations": [
    {
      "traitCode": {
        "kind": "interpretation",
        "value": "body_mass",
        "passage": {
          "kind": "citation",
          "text": "Mus musculus weighed 12.5 kg",
          "evidence": [{"block_id": "b0", "start": 0, "end": 28}]
        }
      },
      "verbatimTraitName": {
        "kind": "citation",
        "text": "weighed",
        "evidence": [{"block_id": "b0", "start": 13, "end": 20}]
      },
      "verbatimScientificName": {
        "kind": "citation",
        "text": "Mus musculus",
        "evidence": [{"block_id": "b0", "start": 0, "end": 12}]
      },
      "verbatimTraitValue": {
        "kind": "citation",
        "text": "12.5",
        "evidence": [{"block_id": "b0", "start": 21, "end": 25}]
      },
      "verbatimTraitUnit": {
        "kind": "citation",
        "text": "kg",
        "evidence": [{"block_id": "b0", "start": 26, "end": 28}]
      }
    }
  ]
}
```

Every other observation field is optional and is `null` when the observation has no value for it. The example omits them.

`bibliographicCitation` is the article citation, stored once beside the observations. It is a plain string, not a citation object, and it has no range in the parsed text. Null when the extractor does not set one. A missing key means null. A blank string is stored as null.

## Field shapes

There are three shapes. The field table below says which shapes each field accepts.

### Citation

A citation stores a printed string and the ranges where it was located.

```json
{"kind": "citation", "text": "12.5", "evidence": [{"block_id": "b0", "start": 21, "end": 25}]}
```

- `text` is printed text. On a field it is the narrow token, such as `12.5` or `kg`. As the passage of an interpretation it is the wider text the value was read from.
- `evidence` is required and has at least one range.
- A range is half-open, `[start, end)`, in one parser block or table cell. `start` and `end` are Unicode code points, the same indexes as a Python `str`, not UTF-16 code units. `end` is greater than `start`.
- For a `TableContent` block, `row` and `column` (0-based, both set or both omitted) select the cell whose text `[start, end)` slices.
- One range is the usual case. A second range is a paragraph that continues in the next column, or adjacent table cells.
- The ranges follow the parser's reading order, and `text` is the concatenation of their slices.

### Interpretation

An interpretation stores a `value` that is read from a passage rather than printed.

```json
{
  "kind": "interpretation",
  "value": "12",
  "passage": {
    "kind": "citation",
    "text": "8 males and 4 females",
    "evidence": [{"block_id": "b1", "start": 40, "end": 61}]
  }
}
```

- `value` is any non-empty string. The passage is a citation, and it grounds the value.
- The value is not the slice. The artifact does not look the value up in the passage.
- Examples: `8 males and 4 females` read as `12`, `8 Mar 1963` read as `1963-03-08`, `Germany` read as `DE`, `M. musculus` read as `Mus musculus`.

### Correction

A correction keeps a narrow citation beside an interpretation of a wider passage.

```json
{
  "kind": "correction",
  "citation": {"kind": "citation", "text": "adult", "evidence": [{"block_id": "b0", "start": 3, "end": 8}]},
  "interpretation": {
    "kind": "interpretation",
    "value": "adult",
    "passage": {"kind": "citation", "text": "adult males", "evidence": [{"block_id": "b0", "start": 3, "end": 14}]}
  }
}
```

A correction keeps the printed token beside a reading of a wider phrase. On a free-text column the reading is the column value, such as `juvenile` for `juv.` or `United States` for `U.S.`. `sex` tries the reading first and then the printed word.

- For a free-text column, the adapter uses the interpretation value. Without a correction it uses the printed citation. `sex` tries the reading first and then the printed word, and keeps the printed word when neither is in the list.
- The narrow citation stays for tracing and for UI highlighting, where its precise range is better than the whole passage.
- Both are grounded. The citation points at the printed token, and the interpretation's passage points at the wider text the value was read from.

## Field table

Each field has one of four shapes. The shape says which kinds of value it accepts.

| Shape | Accepts | Meaning |
|---|---|---|
| **printed** | Citation only. | The printed token is the value. It is an exact citation. |
| **printed + correction** | Citation, or correction. | The printed token, or that token kept beside a reading of a wider phrase. |
| **printed or interpreted** | Citation, or interpretation. | The printed token, or a value read from a wider phrase. The passage grounds the value. |
| **interpreted** | Interpretation only. | The paper does not print the value, such as `LivingSpecimen` or `TRUE`. |

### Choosing a shape

Ask these questions in order for a field.

1. **Is it a required verbatim column?** (`verbatimTraitName`.) It is **printed or interpreted**: the printed token, or a reading when that token is not stored as a citation. `verbatimScientificName` is printed, and it is omitted when the paper does not name a subject. `verbatimTraitValue` is printed, and it is optional when the paper prints a minimum or a maximum and no single value. `verbatimTraitUnit` is printed, and optional, because a measurement can be printed without a unit.
2. **Does the paper ever print the value itself?** If not, it is **interpreted**. `basisOfRecord` is `LivingSpecimen`, and a paper does not print that.
3. **Does the column keep the printed token beside a reading?** Free text does. `sex` does too, because the printed word and a reading of it can both be tried. The field is **printed + correction**.
4. Otherwise the field is **printed or interpreted**. It is the printed token, or a value read from a wider phrase. A number, a date, a country code, and an occurrence id take this shape. The passage grounds the value. It is not a second column value.

The difference between the last two is what is kept beside the reading. Take two fields from the same sentence, `Adult males weighed 12 g, and 8 males and 4 females were caught`:

- `lifeStage` is free text. The printed token `Adult` is kept. A correction can keep `Adult` as the citation, and add a reading `adult` whose passage is `Adult males`.
- `individualCount` is a number read from a phrase. The field is an interpretation, `12`, and the passage `8 males and 4 females` grounds it. If the paper had printed `12`, the field would be a citation instead.

`occurrenceID` is the fourth question, not a correction. A printed catalog number is the citation. An id read from a header plus a cell, or from one side of a split range, is an interpretation. A correction would rewrite an identifier that was already printed.

`sex` is the third question. A citation is the printed word. A correction keeps that word beside a reading, such as `male` for `males`. The row tries the reading first, then the printed word.

Four fields are the exception to question 2: `traitName`, `scientificName`, `traitValue`, and `traitUnit`. Each is an **interpreted** value that sits beside a verbatim column, and it is omitted when the printed token is already the value. The verbatim column holds what was printed, and the paired field holds the resolved or standardized reading, such as `Mus musculus` for a printed `M. musculus` or `forearm length` for a defined `FA`. The interpretation may be stored when the printed citation is absent. A consumer checks that citation when it needs the printed token.

In the table below, the ETS term is the column the adapter fills from the field. A `-` means the field is not an ETS column. The Notes column explains a shape when it is not obvious.

| Field | Shape | Required | ETS term | Notes |
|---|---|---|---|---|
| `traitCode` | interpreted | | - | Optional. The extractor's code for the measurement, such as `body_mass`. A measurement with no code is still an observation. It is not the printed name. A later trait list looks it up. |
| `traitName` | interpreted | | `traitName` | Optional reading of the trait name. The row copies it and warns `not_verified:traitName` until a trait list verifies it. |
| `verbatimTraitName` | printed or interpreted | yes | `verbatimTraitName` | The printed trait name, or a reading of it. A row without it cannot be read. |
| `verbatimScientificName` | printed | | `verbatimScientificName` | An exact citation of the printed name, such as `M. musculus`. Omitted when the paper does not name a subject. |
| `scientificName` | interpreted | | `scientificName` | Paired with `verbatimScientificName`. A name read from the printed citation, such as `Mus musculus`. The printed citation may be absent. A consumer checks it when it needs the printed name. The row copies the reading and warns `not_verified:scientificName` until a taxonomy hit replaces it. |
| `verbatimTraitValue` | printed | | `verbatimTraitValue` | An exact citation of the printed value. Optional when the paper prints a minimum or a maximum and no single value. An observation needs this value or one of those bounds. |
| `traitValue` | interpreted | | `traitValue` | Paired with `verbatimTraitValue`. A cleaned reading of the printed number, in the unit the paper printed. |
| `verbatimTraitUnit` | printed | | `verbatimTraitUnit` | Optional. A measurement can be printed without a unit. |
| `traitUnit` | interpreted | | `traitUnit` | Paired with `verbatimTraitUnit`. A cleaned reading of the printed unit, such as `mm` for `millimetres`. The row copies it and warns `not_verified:traitUnit` until a trait list verifies it. Omitted when the printed token is already that reading. |
| `kingdom` | printed + correction | | `kingdom` | |
| `phylum` | printed + correction | | `phylum` | |
| `taxonClass` | printed + correction | | `class` | Taxonomic class. Named `taxonClass` because `class` is a Python keyword. The ETS column is `class`. |
| `order` | printed + correction | | `order` | |
| `family` | printed + correction | | `family` | |
| `genus` | printed + correction | | `genus` | |
| `sex` | printed + correction | | `sex` | Token list (`male`, `female`, `subadult`, `unknown`, `hermaphrodite`, `mixed`). A citation is the printed word. A correction keeps that word beside a reading. The row tries the reading first, then the printed word. If neither is in the list, the printed word stays. |
| `lifeStage` | printed + correction | | `lifeStage` | Free text, so the printed token is already a usable value. Compare `age`. |
| `age` | printed or interpreted | | `age` | A number. A paper prints `3 years` or `adult`. `adult` belongs in `lifeStage`. |
| `morphotype` | printed + correction | | `morphotype` | |
| `basisOfRecord` | interpreted | | `basisOfRecord` | Token list. A paper does not print `LivingSpecimen`, so there is no citation form. |
| `basisOfRecordDescription` | printed + correction | | `basisOfRecordDescription` | |
| `measurementMethod` | printed + correction | | `measurementMethod` | |
| `measurementResolution` | printed + correction | | `measurementResolution` | |
| `measurementRemarks` | printed + correction | | `measurementRemarks` | |
| `measurementDeterminedBy` | printed + correction | | `measurementDeterminedBy` | |
| `measurementDeterminedDate` | printed or interpreted | | `measurementDeterminedDate` | A date. A paper prints `8 Mar 1963`, read as `1963-03-08`. |
| `aggregateMeasure` | interpreted | | `aggregateMeasure` | `TRUE` or `FALSE`. A paper does not print it. It is read from wording such as `mean of 12`. |
| `statisticalMethod` | printed + correction | | `statisticalMethod` | The phrase the paper printed, such as `mean ± SD`. When the paper gives none, the column stays empty. |
| `individualCount` | printed or interpreted | | `individualCount` | A number. A paper prints `8 males and 4 females`, read as `12`. A missing count stays empty. |
| `dispersion` | printed or interpreted | | `dispersion` | A number. The printed token often carries a sign or a label, such as `± 1.2`. It is read with `verbatimTraitUnit`. A missing dispersion stays empty. |
| `measurementValueMin` | printed or interpreted | | `measurementValue_min` | A number. Often read from a range such as `10-14 g`. It shares the trait unit. |
| `measurementValueMax` | printed or interpreted | | `measurementValue_max` | A number. Often read from a range such as `10-14 g`. It shares the trait unit. |
| `measurementAccuracy` | printed + correction | | `measurementAccuracy` | |
| `occurrenceID` | printed or interpreted | | `occurrenceID` | A printed catalog number is a citation. An id read from a header plus a cell, or from one side of a split range, is an interpretation. |
| `references` | printed + correction | | `references` | The source the paper cites for this measurement. Omitted when the paper itself produced the measurement. |
| `eventID` | printed + correction | | `eventID` | |
| `preparations` | printed + correction | | `preparations` | |
| `samplingProtocol` | printed + correction | | `samplingProtocol` | |
| `year` | printed or interpreted | | `year` | A number. Stored apart from `month`, `day`, and `eventDate`, because a paper may print only some. |
| `month` | printed or interpreted | | `month` | |
| `day` | printed or interpreted | | `day` | |
| `eventDate` | printed or interpreted | | `eventDate` | A date. `8 Mar 1963` is read as `1963-03-08`. |
| `locationID` | printed + correction | | `locationID` | |
| `habitat` | printed + correction | | `habitat` | |
| `decimalLongitude` | printed or interpreted | | `decimalLongitude` | A number. A paper prints `41° S` or degrees and minutes, read as a decimal. |
| `decimalLatitude` | printed or interpreted | | `decimalLatitude` | A number. A paper prints `41° S` or degrees and minutes, read as a decimal. |
| `elevation` | printed or interpreted | | `elevation` | A number. A paper prints a unit, such as `1,200 m`. |
| `geodeticDatum` | printed + correction | | `geodeticDatum` | |
| `verbatimLocality` | printed + correction | | `verbatimLocality` | |
| `country` | printed + correction | | `country` | Free text. The printed name is the value. Compare `countryCode`. |
| `countryCode` | printed or interpreted | | `countryCode` | Two letters, matched ignoring case and written in uppercase. A paper prints `Germany`, read as `DE`. |
| `occurrenceRemarks` | printed + correction | | `occurrenceRemarks` | |

Not in the artifact, because a later step assigns them: `taxonID`, `taxonRank`, `traitID`, `measurementID`, and `warnings`. `taxonRank` is inferred by the ETS adapter (with `not_verified:taxonRank`) until a taxonomy hit fills `taxonID`. A printed kingdom, phylum, class, order, family, or genus stays on the observation.

## Names and values

Field names are the artifact's own, in camelCase, and follow the ETS terms where there is one. `taxonClass`, `measurementValueMin`, and `measurementValueMax` differ from the ETS spellings `class`, `measurementValue_min`, and `measurementValue_max`.

The artifact does not enforce a set of allowed values. An interpretation `value` is a non-empty string. That includes `traitCode`, `sex`, `basisOfRecord`, `aggregateMeasure`, and `traitUnit`. An extractor may constrain its model to a set, or check afterwards. The adapter decides what a value means and warns on one it does not know.

## What the worker checks

The worker validates every artifact before it stores one, whichever extractor produced it. A failure fails the job with `extraction_failed`, and nothing is stored.

1. The artifact matches the schema.
2. It names the extractor and version the job runs.
3. Every observation range is exactly the slice it names. The block must exist, the ranges of one citation must be in reading order, and `text` must be the joined slices. `bibliographicCitation` has no range, so this check skips it.

The schema does not open the parsed text, so check 3 is done by the worker.

## Writing an extractor

- Return the whole artifact. An extractor returns an `ExtractionArtifact` the way a parser returns a `ParserArtifact`.
- Ground every observation field. A field you cannot locate is not stored. If the field is required, drop the observation.
- You may set `bibliographicCitation` to an article citation you already have. Leave it null when you have none. It has no evidence range.
- Keep failed attempts out of the artifact. What the model tried and could not ground belongs in the extractor's logs.
- Keep the number and the unit as the paper printed them. `traitValue`, when stored, is a cleaned reading of the printed number. `traitUnit`, when stored, is a cleaned reading of the printed unit, such as `kg` for `kilograms`.
- `statisticalMethod` is the phrase the paper printed. When the paper gives none, leave it empty. The minimum, the maximum, and the dispersion are the printed numbers, read with `verbatimTraitUnit`.
- You may be stricter than the artifact. An extractor may check names or repair a field before it stores a result.
- The artifact does not record how a range was found. An extractor may find one any way it likes.
