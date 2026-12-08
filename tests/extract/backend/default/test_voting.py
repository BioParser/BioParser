import pytest

from bioparser.extract.backend.default.voting import (
    accepted_name,
    consensus_records,
    numbers_in,
    vote_context,
    vote_values,
)


def test_accepted_name_expands_abbreviations_and_uses_dominance_or_hint() -> None:
    text = "Myotis ater was caught in Borneo. M. ater weighed 5.2 g. Myotis ater is common."
    assert accepted_name("M. ater", text) == "Myotis ater"
    assert accepted_name("M.ater", text) == "Myotis ater"
    ambiguous = "Myotis ater and Miniopterus ater occurred in the region."
    assert accepted_name("M. ater", ambiguous) == ""
    assert accepted_name("M. ater", ambiguous, hint="Myotis ater") == "Myotis ater"


def test_consensus_records_votes_across_abbreviated_and_full_taxa() -> None:
    text = "Myotis ater (M. ater) had forearm length 37.4 mm."
    run1 = [
        {
            "verbatimScientificName": "M. ater",
            "verbatimTraitName": "Forearm length",
            "verbatimTraitValue": "37.40",
            "verbatimTraitUnit": "mm",
            "sex": "Male",
        }
    ]
    run2 = [
        {
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Forearm length",
            "verbatimTraitValue": "37.4",
            "verbatimTraitUnit": "mm",
            "sex": "Female",
        },
        {
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Hallucinated",
            "verbatimTraitValue": "999.9",
        },
    ]
    run3 = [
        {
            "verbatimScientificName": "Myotis ater",
            "verbatimTraitName": "Forearm length",
            "verbatimTraitValue": "37.4",
            "verbatimTraitUnit": "mm",
            "sex": "Female",
        }
    ]
    kept = consensus_records([run1, run2, run3], text, min_votes=2, context_vote=True)
    assert len(kept) == 1
    assert kept[0]["verbatimTraitValue"] == "37.40"
    assert kept[0]["sex"] == "Female"
    assert "scientificName" not in kept[0]


def test_vote_values_rejects_invalid_min_votes_and_numbers_in_parses_decimals() -> None:
    with pytest.raises(ValueError, match="min_votes"):
        vote_values([[]], 2)
    assert numbers_in("5.20 mm, 1,234 g, 3 adults") == {"5.2", "1234", "1.234"}
    assert numbers_in("3 adults", min_value=0) == {"3"}


def test_vote_context_drops_minority_field_when_majority_is_empty() -> None:
    rec = {
        "verbatimScientificName": "Mus musculus",
        "verbatimTraitName": "Mass",
        "verbatimTraitValue": "12.5",
    }
    runs = [
        [{**rec, "verbatimLocality": "Helsinki"}],
        [dict(rec)],
        [dict(rec)],
    ]
    voted = vote_context([{**rec, "verbatimLocality": "Helsinki"}], runs)
    assert "verbatimLocality" not in voted[0]
