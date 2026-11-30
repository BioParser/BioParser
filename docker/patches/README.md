# Image patches

Scripts here rewrite installed Python packages in the same Docker layer as the install. BioParser does not import them. Version pins stay on the `uv pip install` line.

```
patchkit/hooks.py            generic: Hook, Feature, apply_feature. Knows no package.
patchkit/guard.py            isolated(). A patch failure stays inside the patch.
<image>/apply_patches.py     the image's entry point. Lists its FEATURES.
<image>/versions.py          the releases that image's patches are written against.
<image>/<feature>/hooks.py   the feature's hooks and its Feature record.
<image>/<feature>/<module>.py  the runtime, installed into site-packages as a top level module.
```

A hook swaps one exact piece of installed source for a few lines that call the feature's runtime. The runtime holds the logic: plain typed Python that tests import. It may import ``patchkit.guard``. Applying a feature copies that package into site-packages. Applying a feature twice changes nothing. A hook whose source has moved stops the script, so a new release never gets half a patch.

To add a feature, create `<image>/<feature>/` with a `hooks.py` that defines `FEATURE`, then add it to `FEATURES` in the image's `apply_patches.py`. The Dockerfile copies `patchkit` and the image directory, and runs `apply_patches.py` with the site-packages path.

## mineru image

| Feature | Purpose | Upstream status | Check when updating a package |
| --- | --- | --- | --- |
| [glyph_edges](mineru/glyph_edges/hooks.py) | MinerU and DocVortex measure each character box and then throw it away. The patch keeps the boxes so search highlights can follow the text. The runtime's docstring gives the data flow and the `bioparser_lines` wire format. | Not upstream. MinerU 4.2.3, DocVortex 0.6.24. | The network test downloads the wheels for `MINERU_VERSION` and `DOCVORTEX_VERSION`. Every hook must find its source. |
| [table_cells](mineru/table_cells/hooks.py) | Keep each measured table cell box and the character edges inside it. Runs after the glyph patch. Native, tagged, and basic structure-model tables populate `extensions.bioparser_tables`. On **standard** / **advanced**, a second pass OCRs the VLM table crop and reads each VLM cell's text off it. The vision HTML is never replaced. No structure model runs. Row and column bands are fitted to the cells whose text is unique, with equal shares as the fallback. A cell whose text is not found keeps no box and no lines. | Not upstream. MinerU 4.2.3 and DocVortex 0.6.24. | `tests/patches/mineru/test_table_cells_patch.py` applies both features on the pinned wheels. |

Tests are under `tests/patches/`, mirroring this layout. The backend side, which places the glyphs on the stored text, is [glyphs.py](../../src/bioparser/parser/backend/mineru/glyphs.py). Table cell mapping is [tables.py](../../src/bioparser/parser/backend/mineru/tables.py).

### What glyph_edges changes on purpose

The patch adds character boxes. These hooks also change what MinerU runs. Each one is deliberate.

**Standard and advanced OCR.** MinerU runs the recognizer only at medium effort. The patch runs it for every OCR effort, so standard and advanced recognize each detected line too. When the vision model already wrote the block, that text stays. The recognizer's own string is what the character columns were measured against, and the two are aligned where they differ. The extra pass should be small next to the vision model. The parity run will measure it.

### A patch failure

A hook entry point that raises is logged once under its function name and returns a neutral value. The parse continues. The document counts those failures on `bioparser_lines` as `errors`, including a failure from a stage MinerU runs on another thread. `scaled_column_count` returns the column count it was given, so the recognizer still returns its text. `attach_lines` clears its saved state before it returns the document. The parity run treats a log line that says a patch function failed as a failure.
