# MinerU parity harness

Compares one unpatched MinerU image with the patched image and writes one folder per run, `parity-out/20261201T004812Z/`. `report.json` is in that folder. Each measured parse is saved beside it as `baseline/flash/085/1.json` and `patched/flash/085/1.json`, the middle.json for that image, tier, PDF, and repeat. The harness does not build images, and CI does not run it. PDFs stay in the directory you pass. They are not copied into the repo.

## Images

`APPLY_PATCHES=0` skips the patch step. The install and the model download are earlier layers, so the two tags share them. A value other than 0 or 1 fails the build.

```sh
docker build -f docker/mineru.Dockerfile --target gpu --build-arg APPLY_PATCHES=0 -t bioparser-mineru:gpu-baseline .
docker build -f docker/mineru.Dockerfile --target gpu -t bioparser-mineru:gpu .
docker build -f docker/mineru.Dockerfile --target cpu --build-arg APPLY_PATCHES=0 -t bioparser-mineru:cpu-baseline .
docker build -f docker/mineru.Dockerfile --target cpu -t bioparser-mineru:cpu .
```

## Run

The command binds `127.0.0.1:8001`. Stop any container already using that port. A GPU run also needs the card to itself. GPU memory is sampled only for `--device gpu`. A CPU run does not call `nvidia-smi`.

```sh
uv run python scripts/mineru_parity.py \
  --device gpu \
  --baseline-image bioparser-mineru:gpu-baseline \
  --patched-image bioparser-mineru:gpu \
  --pdf-dir /path/to/pdfs \
  --tiers flash basic standard advanced \
  --repeats 3 \
  --out parity-out
```

`--device cpu` uses the CPU images. When `--tiers` is omitted, a CPU run uses `flash` and `basic`, and a GPU run uses every tier. A tier the service does not advertise fails the run with the tier name.

```sh
uv run python scripts/mineru_parity.py \
  --device cpu \
  --baseline-image bioparser-mineru:cpu-baseline \
  --patched-image bioparser-mineru:cpu \
  --pdf-dir /path/to/pdfs \
  --repeats 3 \
  --out parity-out
```

For a first look, pass one tier and `--repeats 1`, and point `--pdf-dir` at a directory with one short PDF.

One container runs at a time, and it stays up across tiers and repeats. The work is split into batches of about 30 measured parses. A batch ends on a whole PDF and tier, so the count can land a little over or under 30. One PDF at one tier is never split. The images alternate which one starts a batch. Each container start parses `tests/parser/fixtures/plos-biology-3000248.pdf` once for every tier in that batch and discards that time, so the timed parse is not the first request on that tier. With two or more repeats, the report lists JSON paths that differ between those repeats of each PDF, on the baseline image and on the patched image. A path that moves there is left out of the failure. A list length is not left out. That PDF is inconclusive, and the indexes after the length stay in the comparison. A path that stays put on both images and still differs between them fails the run. Two repeats can miss a path that would move on a third.

## What fails

The run continues after a comparison failure. It exits non-zero at the end when any of these is true. A slower or larger parse is reported and does not fail the run. A container that cannot start, or a tier the service does not advertise, stops the rest of the run. The parses already saved stay in the run folder.

- A private key is still on the finished document: `_lines`, `bioparser_table_cells`, or `bioparser_chars`.
- After `extensions.bioparser_lines` and `extensions.bioparser_tables` are removed, anything else differs. Public lines, text, type, order, bbox, and `continues_prev` are included. An extra public line fails.
- `extensions.bioparser_lines.errors` is greater than zero.
- The container log for that parse contains a line that says a patch function failed.

Table body HTML is its own section. A change there does not fail the run. The report gives the first differing JSON paths, such as `pages[0].blocks[2].lines[0].bbox[3]`, and groups them by path pattern.

## Measurements

For each PDF, tier, image, and repeat, after the warm-up:

- wall time of `MinerUClient.parse`
- peak container memory from `docker stats` during the parse
- on `--device gpu`, the rise in GPU memory above the sample taken just before that parse
- `middle.json` size as compact UTF-8 JSON, with the extensions and after the strip
- stage lines from the container log for that parse, when MinerU printed them

The report gives the median of the repeats and the percent change against the baseline, plus the worst PDF by wall time. `--leak-run N` keeps the patched container up and parses the set back to back, recording memory after each document.
