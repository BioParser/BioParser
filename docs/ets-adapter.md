# ETS adapter

BioParser outputs the [Ecological Trait-data Standard (ETS)](https://ecologicaltraitdata.github.io/ETS/). The adapter turns an [extraction artifact](extraction-artifact.md) into ETS rows. The artifact stores what the paper said, and the adapter decides what is good enough to show a user.

## Role

- It reads an artifact and returns rows. It never modifies the artifact.
- It does not call the model and does not open the parser artifact.
- Each observation becomes one row, in the artifact's observation order. `measurementID` is the observation's index plus one, so a row can be traced back. The web UI opens a row's evidence with that index (`?observation=`).
- Targeting a new ETS version changes the adapter's mapping. It does not change stored artifacts.
- The adapter does not drop rows. Doubt is reported as a warning.

## What the adapter does not do yet

These need external sources that are not chosen yet:

- **Taxonomy lookup** for `scientificName` and `taxonID`. Until it exists, `taxonID` is empty and every stored name warns `not_verified:scientificName`.
- **Trait list** for `traitID` and `traitValue`. ETS does not define one. Until it exists, those two stay empty. A stored `traitName` is copied and warns `not_verified:traitName`. A stored `traitUnit` is copied and warns `not_verified:traitUnit`. The artifact's `traitCode` and optional `traitValue` and `traitUnit` readings are what a list will use.

## Deviations from ETS

- A missing `individualCount` stays empty. ETS says it defaults to 1.
- A missing `dispersion` stays empty. ETS says it defaults to 0.
- `basisOfRecord`, `aggregateMeasure`, and the range bounds have no default either.

## Name mapping

Artifact fields use their own camelCase names. Only these differ from ETS:

| Artifact | ETS |
|---|---|
| `taxonClass` | `class` |
| `measurementValueMin` | `measurementValue_min` |
| `measurementValueMax` | `measurementValue_max` |

`traitCode` is not an ETS column.

## How values are derived

**Copied as printed.** Names, verbatim trait values, units, and `statisticalMethod` keep the paper's spelling, so `0.20` stays `0.20`. The range and dispersion numbers are read with `verbatimTraitUnit`. A paper that prints only a range leaves `verbatimTraitValue` empty.

**Citation or interpretation.** A field that accepts both uses the interpretation's value when there is one and the printed citation otherwise. A correction's narrow citation is kept for tracing and UI highlighting but not used for the column. Numeric and date columns are parsed from the text. On decimal columns, a unicode minus becomes `-`, and an unambiguous decimal comma such as `15,5` becomes `15.5`. The verbatim value stays as printed. Text that does not parse stays as printed and warns.

**Controlled values.**

- `sex` tries the reading first, then the printed word. If neither is in the ETS list, the printed word stays and the row warns `not_in_vocabulary:sex`.
- `countryCode` is matched ignoring case and written in uppercase. Other text stays and warns.
- `basisOfRecord` and `aggregateMeasure` outside their lists stay empty and warn.

**Dates.** `eventDate` and `measurementDeterminedDate` are written as `YYYY`, `YYYY-MM` or `YYYY-MM-DD`, keeping the reported precision. A numeric day and month are converted only when one number is greater than 12. Otherwise the text stays and warns `ambiguous_date`. A parsed `eventDate` fills missing `year`, `month` and `day` up to its precision. A conflicting existing value warns `date_mismatch`.

**Taxon rank.** `taxonRank` is inferred in lowercase from `scientificName`, or from `verbatimScientificName` when that is absent. Parentheses are removed first, and qualifiers (`cf.`, `aff.`, `nr.`, `?`) are skipped. `sp. nov.` is `species`. A numbered placeholder such as `sp. 1` is `species`. A bare `sp.` or `spp.` is `genus`, or `species` when another epithet follows. Otherwise one word uses a suffix (`-oidea`, `-idae`, `-inae`, `-ini`) or `genus`. `-ina` is not a suffix, because genera such as Blarina end that way. Two epithets give `species` and three give `subspecies`. The count stops at an author word (`&`, `and`, `et`, `ex`), a capital, or a digit. An inferred rank warns `not_verified:taxonRank`. The rule is in the adapter's `assess` code.

**Taxon and trait names.** `verbatimScientificName` stays the printed span, such as `M. musculus`. A stored `scientificName` is the model's reading of the accepted name, such as `Mus musculus`. A stored article-derived `traitName`, such as `forearm length` for a defined `FA`, is copied onto `traitName` and warns `not_verified:traitName`. A printed kingdom, phylum, class, order, family or genus is copied.

**Trait unit.** `verbatimTraitUnit` is the printed unit. `traitUnit` is copied when the artifact stored a normalized reading, such as `mm` for a printed `millimetres`, and the row warns `not_verified:traitUnit`. It stays empty when the printed token is already that reading. `traitValue` stays empty until a trait list standardizes the measurement.

**Other columns.** `references` is copied from `observation.references` and stays `null` when the paper produced the measurement itself. `occurrenceID` is the printed token or a value read from a wider phrase.

## Dataset citation and row references

The source document is recorded once on the dataset. Rows record only sources the paper cites.

| Term | Stored in | Value |
|---|---|---|
| `bibliographicCitation` | The extraction artifact, copied onto `EtsResult` and returned by `GET /api/jobs/{job_id}/ets` | The extractor's article citation, or null. The string has no evidence range. The job results page shows it. |
| `author` | `EtsResult` | Defaults to `BioParser`. |
| `references` | Each `EtsRow` | The source the paper cites for that value. |

Neither `bibliographicCitation` nor `author` is repeated on every row in the API response. The frontend CSV export appends both to each exported row.

## Warnings

A warning means a row was built with something missing or doubtful. Each is a short code, optionally with the field name, such as `not_numeric`, `out_of_range`, `not_a_date`, `bounds_reversed:measurementValue_min,measurementValue_max` or `hand_edited:<column>`. The codes are defined in the adapter. The web UI shows them next to the row.

## Open decisions

- Which of `verbatimScientificName` and `scientificName` the taxonomy lookup tries first.
- The taxonomy source.
- The trait list.
