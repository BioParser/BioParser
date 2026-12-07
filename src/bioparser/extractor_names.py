"""Extractor names.

Kept outside `bioparser.extract` on purpose: importing that package loads the
vLLM client. Code that only needs to know which names are valid can import this
module cheaply.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final, Literal

# The names the API accepts. A Literal becomes an enum in the OpenAPI schema, so the
# frontend's generated types list the same names.
ExtractorName = Literal["default"]

# Final keeps the Literal type: mypy sees Literal["default"], not str.
DEFAULT_EXTRACTOR_NAME: Final = "default"

# Bump the version when the extractor's output changes. A new version gets a new
# extraction path, so results from the old version are not reused.
<<<<<<< HEAD
EXTRACTOR_VERSIONS: Mapping[str, str] = MappingProxyType({DEFAULT_EXTRACTOR_NAME: "5"})
EXTRACTORS = tuple(EXTRACTOR_VERSIONS)
=======
EXTRACTOR_VERSIONS: Mapping[str, str] = MappingProxyType({DEFAULT_EXTRACTOR_NAME: "4"})
EXTRACTORS = tuple(EXTRACTOR_VERSIONS)
# Retired backends stay readable on stored jobs. New jobs and get_extractor accept only EXTRACTORS.
REMOVED_EXTRACTOR_NAMES: Final = ("mendel",)
STORED_EXTRACTOR_NAMES: Final = EXTRACTORS + REMOVED_EXTRACTOR_NAMES
>>>>>>> f9f92791 (Keep stored mendel extractor jobs readable)
