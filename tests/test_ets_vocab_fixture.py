import json
from pathlib import Path
from typing import get_args

from bioparser.ets.vocab import BasisOfRecord, Sex

FIXTURE = Path(__file__).parent / "fixtures" / "ets_edit_vocab.json"


def test_vocab_fixture_matches_python() -> None:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["sex"] == list(get_args(Sex))
    assert data["basisOfRecord"] == list(get_args(BasisOfRecord))
    assert data["aggregateMeasureWire"] == ["TRUE", "FALSE"]
