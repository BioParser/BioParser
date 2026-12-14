# Annotation guide for ETS trait labels

This guide defines the 20 Ecological Trait-data Standard (ETS) columns and the annotation rules used by
BioParser's default extractor and the models trained on them in the companion
[fine-tuning repository](https://github.com/BioParser/fine-tuning). Read it to label articles or to
understand what the extractor is meant to produce. See [extraction-artifact.md](extraction-artifact.md)
for how observations are grounded to parser blocks and table cells, and
[ets-adapter.md](ets-adapter.md) for how stored observations become ETS rows.

## 1. Main rules

1. **Copy, do not calculate.** Write each value as the article writes it. Do not convert units,
   round, or calculate a value (for example, an SD from an SE). A calculated value has no place in
   the article, so it cannot have evidence.
2. **One record is one value group.** One taxon, one trait, and one reported value group: for
   example one row of a table, or one value for each sex, life stage, or locality as the article
   reports it.
3. **Only what the article states.** If the article does not state a value, leave the cell empty.
   An empty cell is better than a guessed value.
4. **Use the same rule across all articles.** Rules applied inconsistently across articles introduce
   label noise.
5. **Label all tables that contain trait measurements.** Unlabeled tables with measurements are
   treated as non-trait tables during training.

## 2. The 20 ETS columns

Note: the table also includes the derived/normalized columns `traitName` and `traitUnit`;
section 5 (ETS output format rules) refines the rules below for `verbatimScientificName`,
`scientificName`, `taxonRank`, `verbatimTraitName`, `traitName`, `traitUnit`, `statisticalMethod`,
`sex`, `lifeStage`, `bibliographicCitation`, and `references`.

| Column | Rule |
|---|---|
| `bibliographicCitation` | The article citation, stored once on the extraction artifact and copied to the ETS dataset (`GET /api/jobs/{job_id}/ets`, alongside `author`). Null when the extractor did not set one. The string has no evidence range. The frontend CSV export appends it to every row. |
| `verbatimScientificName` | Scientific name of the measured taxon as printed in the article. |
| `scientificName` | Expanded/accepted scientific name when resolved from the article text (for example `"M. ater"` -> `"Myotis ater"`). |
| `taxonRank` | Derived in lowercase from `scientificName`, or from `verbatimScientificName` when that is absent. Two epithets give `species`, as do `sp. nov.` and a numbered placeholder such as `sp. 1`. Three epithets give `subspecies`. One word is a rank from its suffix (`-oidea` superfamily, `-idae` family, `-inae` subfamily, `-ini` tribe) or `genus`. `-ina` is not a rank, because genera such as Blarina end that way. |
| `verbatimTraitName` | Trait name as written in the article (table label or defined abbreviation form such as `"zygomatic width (ZYW)"`, `"HB - head and body length"`, `"FA: forearm length"`). |
| `traitName` | Article-derived reading of the printed trait name, such as `forearm length` for a defined `FA`. Filled from a definition in the article when the model did not set one. The row copies it and warns `not_verified:traitName`. |
| `verbatimTraitUnit` | Unit as written (`mm`, `g`, `kHz`). Omitted when no unit is printed (ratios, indices, counts). |
| `traitUnit` | Normalized unit reading when the article prints a synonym (for example `mm` for `millimetres`). Omitted when the printed token is already that reading. The row copies it and warns `not_verified:traitUnit`. |
| `individualCount` | Number of individuals (`n`) the value is based on, as stated in the article. |
| `measurementValue_min` | Minimum of a reported range (`min–max`). |
| `measurementValue_max` | Maximum of a reported range (`min–max`). |
| `dispersion` | Reported SD or SE number, as written. |
| `statisticalMethod` | Dispersion statistic as stated (`SD`, `SE`, `standard deviation`, etc.), only when stated alongside `dispersion`. |
| `verbatimTraitValue` | Reported trait value (typically the mean or single specimen value), as written. |
| `sex` | `male`, `female`, `mixed` (or the article's phrase for both sexes), or `unknown`, only when stated for the value. |
| `lifeStage` | Life stage as stated (for example `Adult`, `Juvenile`, `Subadult`). |
| `measurementDeterminedBy` | Person who took the measurement, if explicitly stated. |
| `verbatimLocality` | Sampling locality as written. |
| `references` | Source cited by the article for this value (for example `"Smith 1990"`). Empty for the article's own original measurements. |
| `measurementMethod` | Optional curator column describing the measurement method. |
| `measurementRemarks` | Optional curator column for measurement remarks. |
| `measurementAccuracy` | Optional curator column for measurement accuracy. |

## 3. When to write no records

- A table without trait measurements (localities, museum accession numbers, model statistics):
  no records.
- A value not present in the article (calculated values, values only in an unparsed supplement):
  no record.
- Statistics that are not trait values (p-values, correlations, regression coefficients, PCA
  loadings or variance explained): no record.

## 4. Gold annotation rules

Each gold record is tied to its exact evidence in the article: table cells or the source sentence.

- **R1. Each stated value is a record.** Every measurement stated for a specimen or group in a
  table or sentence is one record.
- **R2. A repeat is not a new record.** Prose repeating numbers already tabulated in a table, or a
  summary table repeating another table, does not create duplicate records; the first table holds
  the evidence.
- **R3. Copy, do not calculate.** Do not fabricate unprinted means, SDs, or ranges.
- **Copy errors of the article as written.** For example, a printed mean outside its printed range
  is preserved verbatim and flagged with ETS warnings rather than silently edited.
- **Single specimen value:** store in `verbatimTraitValue` with `individualCount = 1`, not
  `min = max = value`.
- **Sex and life stage:** record only when the table, caption, or sentence states them for the
  values. A sample combining both sexes uses the stated phrase or `mixed`. Undefined codes produce
  no value.
- **Source (`references`):** empty for measurements reported by the article itself;
  otherwise the cited source without footnote markers.
- **Sample size (`individualCount`):** recorded as stated in the cell, header (`n = 13`), column,
  row, or sentence.
- **Excluded values:** approximate qualifiers (`~4.5 mm`), inequality bounds (`< 5 mm`, `> 47 mm`),
  and non-trait statistics (PCA loadings, distances, test statistics).

## 5. ETS output format and grounding

BioParser's default extraction path grounds every model record against the parsed document and
emits ETS rows through the ETS adapter:

- **Values as stated, with evidence.** Every extracted measurement carries verified `TextRange`
  evidence pointing to the exact parser block (and 0-based `row`, `column` for table cells) or
  text span. Unlocated values are discarded.
- **Derived values and warnings.** Derived fields such as `taxonRank` (inferred in lowercase from
  `scientificName` or `verbatimScientificName`), unverified `scientificName` expansions,
  article-derived `traitName`, and normalized `traitUnit` record ETS warnings in `warnings` rather
  than hiding uncertainty.
- **Vocabulary fields (`sex`, `lifeStage`).** Shorthand codes printed in tables (`F`, `M`, `♀`,
  `♂`, `ad.`, `juv.`) are normalized to their ETS terms while keeping a grounded `Correction`
  pointing at the exact printed token.
- **Statistical method and dispersion.** `statisticalMethod`, `individualCount`, and `dispersion`
  remain empty when not stated in the article.
- **Names.** `verbatimScientificName` keeps the text printed in the article (for example
  `"M. ater"`), while `scientificName` stores the resolved full name (`"Myotis ater"`) when the
  article defines or expands it. Table trait labels strip trailing unit parentheses (`"FA (mm)"`
  -> trait `"FA"`, unit `"mm"`), preserving superscripts and subscripts (`CM³L` vs `CM₃L`).
  A definition in the article can fill `traitName`, such as `forearm length` for `FA`.
- **Life stages.** Separate records are kept for each stated life stage (`adult`, `subadult`,
  `juvenile`).
- **Supplementary files.** Supplementary files are only processed when explicitly supplied as
  input; BioParser does not fetch external supplements automatically.
