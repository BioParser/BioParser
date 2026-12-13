"""Parser backend names.

Kept outside `bioparser.parser` on purpose: importing anything from that package
loads the MinerU mapper. Code that only needs to know which names are valid, such
as job state, can import this module cheaply.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal

# The names the API accepts. A Literal becomes an enum in the OpenAPI schema, so the
# frontend's generated types list the same names.
ParserName = Literal["mineru"]

# Final keeps the Literal type: mypy sees Literal["mineru"], not str.
DEFAULT_PARSER_NAME: Final = "mineru"
MINERU_PARSER_NAME: Final = "mineru"

# Bump a backend's version when its output changes. A new version gets a new parse-result
# path, so results from the old version are not reused. mineru: 2 is MinerU 4.0.12, 3 is MinerU 4.2.3
# with spans, 4 stores glyph edges, 5 repairs Advent symbol fonts, 6 stores the
# measured glyph edges on each text line, 7 adds table cell boxes and glyph
# lines, and finds the cells of advanced tier tables, 8 collapses spaced digits
# inside MinerU math formulas (<eq> table cells and inline/display equations),
# 9 preserves numeric <sup>/<sub> as Unicode script digits and strips footnote letter marks in tables.
PARSER_VERSIONS: Mapping[str, str] = MappingProxyType({MINERU_PARSER_NAME: "9"})
PARSER_BACKENDS = tuple(PARSER_VERSIONS)
# Retired backends stay readable on stored jobs. New jobs and get_parser accept only PARSER_BACKENDS.
REMOVED_PARSER_NAMES: Final = ("default",)
STORED_PARSER_NAMES: Final = PARSER_BACKENDS + REMOVED_PARSER_NAMES
