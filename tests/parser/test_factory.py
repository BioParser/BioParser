import pytest

from bioparser.parser.backend.factory import get_parser
from bioparser.parser.backend.mineru.parser import MinerUParser
from bioparser.parser.errors import ParserBackendUnavailableError
from bioparser.parser_names import (
    DEFAULT_PARSER_NAME,
    MINERU_PARSER_NAME,
    PARSER_BACKENDS,
    PARSER_VERSIONS,
)


def test_mineru_is_the_registered_parser() -> None:
    assert isinstance(get_parser(MINERU_PARSER_NAME), MinerUParser)
    assert DEFAULT_PARSER_NAME == MINERU_PARSER_NAME == "mineru"
    assert PARSER_VERSIONS["mineru"] == "7"


@pytest.mark.parametrize("name", PARSER_BACKENDS)
def test_every_versioned_parser_can_be_built(name: str) -> None:
    parser = get_parser(name)
    assert callable(parser.parse)


def test_removed_default_parser_is_unavailable() -> None:
    with pytest.raises(ParserBackendUnavailableError, match="default"):
        get_parser("default")
