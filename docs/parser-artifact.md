# Parser artifact

The parser artifact is the file a parser writes for one PDF. It holds the text and tables of the paper as ordered blocks, with page positions. The extractor reads it, and the web UI uses it to highlight evidence on the PDF. How it is produced is in [parser.md](parser.md). The model classes are in `bioparser.parser.models`, and they are the authority on the exact fields.

## Principles

- Blocks are in reading order, and every block has a stable ID. Extraction artifacts cite blocks by that ID and by character range, so the text of a block never changes after it is stored.
- Positions are page-relative. Boxes are normalised to 0 to 1 with the origin at the top left, so they do not depend on the page size.
- The artifact describes the paper. It knows nothing about traits, models or ETS.
- A gap in the parse is recorded as a problem, and the parse still succeeds.

## Shape

```json
{
  "schema_version": "<n>",
  "checksum": "<sha256 of the original PDF>",
  "parser": {
    "name": "mineru",
    "version": "<n>",
    "configuration": {"tier": "basic"}
  },
  "pages": [
    {
      "page_number": 1,
      "width": 609.1,
      "height": 783.0,
      "blocks": [
        {
          "block_id": "<id>",
          "order": 1,
          "kind": "text",
          "role": "title",
          "bbox": {"x0": 0.08, "y0": 0.13, "x1": 0.88, "y1": 0.16},
          "content": {"type": "text", "text": "First record of ...", "heading_level": 1, "lines": []}
        }
      ]
    }
  ],
  "problems": []
}
```

| Field | Meaning |
|-------|---------|
| `checksum` | SHA-256 of the original PDF, even when the parsers read a repaired copy. |
| `parser` | Name, version and settings that produced the artifact, such as the MinerU tier. |
| `pages` | One entry per page, with its size and blocks. |
| `problems` | Gaps the parse noticed, each a code and a count. Empty when there is nothing to warn about. |

## Blocks

A block is either text or a table. Its `role` says what it is for: `title`, `heading`, `body`, `list`, `caption`, `footnote`, `header`, `footer` or `reference`. The extractor skips headers, footers and references. `continuation_of` links a block to the one it continues, such as a table that runs onto the next page.

**Text blocks** have a `text` string and optional `lines`. Each line covers a range of the text, `start` to `end` as Unicode code points, and stores a left and right edge for every character. This is what lets the UI highlight exactly the characters an observation cites. A character with no ink, such as an inserted space, has a null edge.

**Table blocks** hold `cells`. Each cell has `row`, `column`, `text`, optional spans, a box and the same kind of `lines`. A cell the parser could not measure has no box. Extraction artifacts cite table text by cell, using the same `row` and `column`.

## Problems

A problem has a code and a count. Today the codes come from the symbol-font repair described in [parser.md](parser.md#symbol-font-repair). The public job and ETS responses do not carry them. The web UI explains each one next to the evidence.

## Versions and reuse

The artifact has its own `schema_version`, separate from the parser's version. A new parser version or setting gives a new storage path, so old artifacts are not reused. See [architecture.md](architecture.md#artifacts-and-storage).

## Writing a parser

A parser implements the `PdfParser` protocol and returns a whole artifact. The artifact must validate against the models above. It must not change a block's text after returning it, because extraction artifacts point into that text.
