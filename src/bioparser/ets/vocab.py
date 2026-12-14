"""Match text to an ETS controlled value. A miss is not coerced.

Lists stay aligned with frontend/src/results/editVocab.ts through
tests/fixtures/ets_edit_vocab.json (see tests/test_ets_vocab_fixture.py).
"""

from typing import Literal

Sex = Literal["male", "female", "subadult", "unknown", "hermaphrodite", "mixed"]
BasisOfRecord = Literal[
    "LivingSpecimen",
    "PreservedSpecimen",
    "FossilSpecimen",
    "literatureData",
    "traitDatabase",
    "expertKnowledge",
]
_SEX: dict[str, Sex] = {
    "male": "male",
    "female": "female",
    "subadult": "subadult",
    "unknown": "unknown",
    "hermaphrodite": "hermaphrodite",
    "mixed": "mixed",
}
_BASIS: dict[str, BasisOfRecord] = {
    "livingspecimen": "LivingSpecimen",
    "preservedspecimen": "PreservedSpecimen",
    "fossilspecimen": "FossilSpecimen",
    "literaturedata": "literatureData",
    "traitdatabase": "traitDatabase",
    "expertknowledge": "expertKnowledge",
}


def match_sex(text: str) -> Sex | None:
    """ETS sex token. Matching ignores case. Abbreviations do not match."""
    return _SEX.get(text.casefold())


def match_basis(text: str) -> BasisOfRecord | None:
    """One of the six ETS basisOfRecord tokens. Matching ignores case."""
    return _BASIS.get(text.casefold())


def match_aggregate(text: str) -> bool | None:
    """TRUE or FALSE, ignoring case. Any other text does not match."""
    folded = text.casefold()
    if folded == "true":
        return True
    if folded == "false":
        return False
    return None
