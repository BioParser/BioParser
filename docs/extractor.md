# Extractor

The extractor turns a parser artifact into an [extraction artifact](extraction-artifact.md): one observation per measurement, each field tied to the text it came from. The extractor worker runs it after the parser. Jobs name it with `extractor: "default"`, the only extractor today.

The default extractor asks a fine-tuned model, served by vLLM, for trait records. It then links every value back to the parsed text. Training and evaluation of those models live in the [fine-tuning repository](https://github.com/BioParser/fine-tuning). The labelling rules are in [annotation.md](annotation.md).

## Models

vLLM serves the model named by `VLLM_MODEL`. The choices and how to get access are in [docker-compose.md](docker-compose.md#models). The extractor works with the fine-tuned models. Its prompt and output format are written for them.

## Pipeline

The code is under `src/bioparser/extract/backend/default/`.

1. **Render and clean.** The parser artifact becomes Markdown. Flat tables are pipe tables. Tables with spans stay HTML. Headers, footers and reference lists are dropped.
2. **Split into blocks.** The text is cut into blocks that fit a character budget. Table content counts double toward that budget. If a block does not fit the model's context window, the budget is halved until it does.
3. **Gate.** For each block the model is asked for one token first. If the probability of "no records" is above the threshold, the block is skipped. That skip is not logged as a warning.
4. **Sample.** Each remaining block is sent to the model, which writes trait records as text.
5. **Vote.** On the GPU stack, several samples are drawn and a record is kept only when enough samples agree. On CPU, one greedy pass is used and there is no voting.
6. **Post-process.** Taxon names, trait labels, article-defined `traitName` expansions, sex and life stage are normalised with deterministic rules.
7. **Ground.** Each value is located in the parser blocks or table cells it came from; printed units (`verbatimTraitUnit`) are kept apart from normalized unit readings (`traitUnit`, such as `mm` for printed `millimetres`). Values that cannot be located are dropped, and so are observations missing a required field.

The worker then validates the result before storing it. See [architecture.md](architecture.md#data-flow-between-stages).

## Settings

| Variable | Effect |
|----------|--------|
| `BIOPARSER_EXTRACT_SAMPLES` | Samples per block. `0` means one greedy pass with no voting. |
| `BIOPARSER_EXTRACT_MIN_VOTES` | Samples that must agree to keep a record. Needs `SAMPLES` above 0. |
| `BIOPARSER_EXTRACT_DECISION_THRESHOLD` | Probability above which a block is skipped as having no records. |
| `BIOPARSER_EXTRACT_BLOCK_CHARS` | Character budget per block. |
| `BIOPARSER_EXTRACT_MAX_CONCURRENCY` | Maximum concurrent vLLM requests per extraction job (`4` on GPU, `1` on CPU/OKD). |
| `BIOPARSER_EXTRACT_TIME_LIMIT_SECONDS` | Time limit for one extraction. |
| `BIOPARSER_VLLM_REQUEST_TIMEOUT_SECONDS` | Timeout for one request to vLLM. |

The GPU Compose overlay defaults to sampling with voting, and the CPU overlay defaults to a single pass. Current defaults are in `.env.example` and the Compose files.

The gate needs token probabilities from vLLM. The CPU vLLM image on OKD needs the patches under [manifests/vllm/](../manifests/vllm/README.md): a logprob patch, and an int8 fallback on CPUs without native bfloat16.

## Failures

| Cause | Result |
|-------|--------|
| vLLM is unavailable or errors out | The job is not judged and is retried |
| vLLM cannot answer the request, or its answer breaks the output format | Job fails permanently as `extraction_failed` |
| A stored range does not match the text it names, or ranges are out of order | Job fails permanently as `extraction_failed`, nothing is stored |

## Versions and paths

The extractor has a version in `bioparser.extractor_names`, bumped whenever its output changes. The version and the job ID are part of the extraction artifact path, so a new version never reuses old results, and each job gets its own result. See [architecture.md](architecture.md#artifacts-and-storage).

## Adding an extractor

An extractor implements the `Extractor` protocol in `bioparser.extract.protocol`: `artifact_path_segments(job)` and `extract(parser_artifact)`, which returns a whole extraction artifact. Register its name in `bioparser.extractor_names` and `bioparser.extract.backend.factory`. The rules every extractor must follow are in [extraction-artifact.md](extraction-artifact.md#writing-an-extractor).
