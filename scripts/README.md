# Scripts

Tools that live outside `src/bioparser`. They are not part of the installed library.

Run host tools from the repository root with `uv run python scripts/<name>.py …`, except `generate_secrets.py`, which uses stdlib-only `python3`.

| Script | Use |
|--------|-----|
| `generate_secrets.py` | Make Docker Compose secret files (`python3 scripts/generate_secrets.py`). |
| `openapi.py` | Write OpenAPI JSON (`uv run python scripts/openapi.py path/to/openapi.json`). `npm run gen:api` in `frontend/` also runs openapi-typescript for `schema.d.ts`. |
| `pdfparse.py` | Parse a PDF on the host (`uv run python scripts/pdfparse.py …`). |
| `pdf_view.py` | PDF viewer with parser overlays (`uv run python scripts/pdf_view.py …`). |
| `test_prompt.py` | Send one prompt to vLLM (`uv run python scripts/test_prompt.py …`). |
| `mineru_parity.py` | Compare patched and unpatched MinerU images (`uv run python scripts/mineru_parity.py …`). See [mineru_parity_lib/README.md](mineru_parity_lib/README.md). |

See the README and [docs/parser.md](../docs/parser.md) for examples.