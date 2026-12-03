from bioparser.extract.backend.default.prompt import (
    NO_RECORDS,
    SYSTEM_PROMPT,
    parse_model_text,
    stop_loop,
)


def test_parse_model_text_expands_ditto_carries_ref_and_dedupes() -> None:
    output = (
        "ref=Smith, 2020\ttaxon=Mus musculus\trank=Species\ttrait=Body mass\t"
        "unit=g\tn=12\tmin=10.1\tmax=14.2\tdisp=0.4\tstat=SD\tvalue=12.5\t"
        "sex=Male\tstage=Adult\tlocality=Helsinki\tsource=Original study\n"
        'taxon="\ttrait=Tail length\tunit=mm\tvalue=81.7\tsource="\n'
        'taxon="\ttrait=Tail length\tunit=mm\tvalue=81.7\tsource="'
    )
    rows = parse_model_text(output)
    assert len(rows) == 2
    assert rows[0]["verbatimScientificName"] == "Mus musculus"
    assert rows[0]["statisticalMethod"] == "SD"
    assert rows[1]["references"] == "Smith, 2020"
    assert rows[1]["verbatimScientificName"] == "Mus musculus"
    assert rows[1]["associatedReferences"] == "Original study"


def test_parse_model_text_handles_no_records_thinking_and_truncation() -> None:
    assert parse_model_text(NO_RECORDS) == []
    assert parse_model_text("<think>reasoning</think>\nno records") == []
    partial = "taxon=Mus musculus\ttrait=Body mass\tvalue=12.5\ntaxon=Mus musc"
    rows = parse_model_text(partial, complete=False)
    assert len(rows) == 1 and rows[0]["verbatimTraitValue"] == "12.5"


def test_stop_loop_truncates_repeating_lines() -> None:
    cycle = [f"taxon=Mus musculus\ttrait=Trait {i}\tvalue=12.{i}" for i in range(4)]
    truncated, looped = stop_loop("\n".join(cycle * 12))
    assert looped is True
    assert len(truncated.splitlines()) == 40
    clean, not_looped = stop_loop("\n".join(cycle * 3))
    assert not_looped is False and len(clean.splitlines()) == 12


def test_system_prompt_contains_all_sixteen_ets_v6_keys() -> None:
    assert (
        "ref taxon rank trait unit n min max disp stat value sex stage by locality source"
        in SYSTEM_PROMPT
    )
