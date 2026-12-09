# Image patches

Scripts here rewrite installed Python packages. The MinerU image runs `apply_patches.py` in its own layer after the model download, so `APPLY_PATCHES=0` can share the install and the models. BioParser does not import them. `mineru` and `docvortex` version pins live in [`docker/mineru/`](../mineru/) lock inputs; see [`docker/mineru/README.md`](../mineru/README.md).

```
patchkit/hooks.py            generic: Hook, Feature, apply_feature. Knows no package.
patchkit/guard.py            isolated(). A patch failure stays inside the patch.
<image>/apply_patches.py     the image's entry point. Lists its FEATURES.
<image>/versions.py          the releases that image's patches are written against.
<image>/<feature>/hooks.py   the feature's hooks and its Feature record.
<image>/<feature>/<module>.py  the runtime, installed into site-packages as a top level module.
```

A hook swaps one exact piece of installed source for a few lines that call the feature's runtime. The runtime holds the logic: plain typed Python that tests import. It may import ``patchkit.guard``. Applying a feature copies that package into site-packages. Applying a feature twice changes nothing. A hook whose source has moved stops the script, so a new release never gets half a patch.

To add a feature, create `<image>/<feature>/` with a `hooks.py` that defines `FEATURE`, then add it to `FEATURES` in the image's `apply_patches.py`. The Dockerfile copies `patchkit` and the image directory after the model download, and runs `apply_patches.py` with the site-packages path unless `APPLY_PATCHES=0`. A value other than 0 or 1 fails the build.

## mineru image

| Feature | Purpose | Upstream status | Check when updating a package |
| --- | --- | --- | --- |
| [glyph_edges](mineru/glyph_edges/hooks.py) | MinerU and DocVortex measure each character box and then throw it away. The patch keeps the boxes so search highlights can follow the text. The runtime's docstring gives the data flow and the `bioparser_lines` wire format. | Not upstream. MinerU 4.2.3, DocVortex 0.6.24. | The network test downloads the wheels for `MINERU_VERSION` and `DOCVORTEX_VERSION`. Every hook must find its source. |
| [table_cells](mineru/table_cells/hooks.py) | Keep each measured table cell box and the character edges inside it. Runs after the glyph patch. Native PDF tables, basic structure-model tables, and standard or advanced vision tables all read their cell text off one crop OCR. The runtime's docstring gives those routes and the `bioparser_tables` wire format. | Not upstream. MinerU 4.2.3 and DocVortex 0.6.24. | `tests/patches/mineru/test_table_cells_patch.py` applies both features on the pinned wheels. |

Tests are under `tests/patches/`, mirroring this layout. The backend side, which places the glyphs on the stored text, is [glyphs.py](../../src/bioparser/parser/backend/mineru/glyphs.py). Table cell mapping is [tables.py](../../src/bioparser/parser/backend/mineru/tables.py).

### What glyph_edges changes on purpose

The patch adds character boxes. These hooks also change what MinerU runs. Each one is deliberate.

**Standard and advanced OCR.** MinerU runs the recognizer only at medium effort. The patch runs it for every OCR effort, so standard and advanced recognize each detected line too. When the vision model already wrote the block, that text stays. The recognizer's own string is what the character columns were measured against, and the two are aligned where they differ. The extra pass should be small next to the vision model. The [parity harness](../../scripts/mineru_parity_lib/README.md) measures it.

### What table_cells changes on purpose

The patch adds cell boxes. These hooks also change what MinerU runs. Each one is deliberate.

**Table OCR resolution.** MinerU shrinks a table crop until its long side is 960. The patch leaves table OCR crops as large as 4000, so a wide table of small digits is read from a larger image. That is what made dense tables agree more closely with the vision model. Body text OCR and the orientation model stay at 960. Table HTML can differ. The [parity harness](../../scripts/mineru_parity_lib/README.md) lists those differences on their own and measures the extra OCR.

**Native tables.** MinerU skips a table that already has HTML. The patch still OCRs that crop and reads the cell boxes from it. The structure models do not run, and the HTML stays. The extra cost is that OCR.

**Standard and advanced.** The vision model returns the table as HTML and no cell boxes. A second pass OCRs the crop and reads each cell from it. The vision HTML stays, and no structure model runs on that pass. The [parity harness](../../scripts/mineru_parity_lib/README.md) measures the pass.

### A patch failure

A hook entry point in either patch that raises is logged once under its function name and returns a neutral value. The parse continues. The document counts those failures on `bioparser_lines` as `errors`, including a failure from a stage MinerU runs on another thread. A glyph failure still returns the recognizer text, and `attach_lines` clears its saved state before it returns the document. A table failure returns no cells, and the table keeps the HTML MinerU already wrote. The vision cell pass is the same: a bad crop is logged and the parse moves on. The [parity harness](../../scripts/mineru_parity_lib/README.md) treats a log line that says a patch function failed as a failure.
