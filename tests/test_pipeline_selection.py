"""Which pipeline analyses a bill: every branch of the rule, both cut-offs."""

from backend.analysis.pipeline_selection import Settings, select
from backend.bill_inputs import BillInputs, ExistingSection


def _bill(draft: int, *bempfs: int, existing: int = 0) -> BillInputs:
    sections = tuple(ExistingSection(f"g/__{i}", "G", f"§ {i}", "", None, None, "x" * 1000,
                                     "geaendert", (), (), "h") for i in range(existing))
    return BillInputs("T", "21/1", "x" * draft,
                      tuple((f"21/{n}", "x" * size) for n, size in enumerate(bempfs)),
                      sections or None)


LIMIT = Settings(max_input_chars=100)
BATCHED = Settings(max_input_chars=100, batched=True, batched_above=100, batched_max=400)


def test_the_red_team_reads_the_draft_within_the_limit():
    assert select(_bill(100, 50), "red_team", LIMIT) == "red_team"  # Bempfs do not count
    assert select(_bill(101), "red_team", LIMIT) == "too_long"
    assert select(_bill(101), "red_team", BATCHED) == "too_long"  # never batched


def test_batched_off_is_global_within_the_limit_else_too_long():
    assert select(_bill(60, 40), "lektor", LIMIT) == "global"
    assert select(_bill(60, 41), "lektor", LIMIT) == "too_long"
    assert select(_bill(101), "lektor", Settings(100, batched_above=50)) == "too_long"
    assert select(_bill(60), "lektor", Settings(100, batched_above=50)) == "global"


def test_existing_sections_never_count():
    assert select(_bill(100, existing=5), "lektor", LIMIT) == "global"


def test_auto_batches_between_the_two_cut_offs():
    assert select(_bill(100), "lektor", BATCHED) == "global"
    assert select(_bill(60, 41), "lektor", BATCHED) == "batched"
    assert select(_bill(400), "lektor", BATCHED) == "batched"
    assert select(_bill(300, 101), "lektor", BATCHED) == "too_long"
    assert select(_bill(10 ** 7), "lektor", Settings(100, batched=True)) == "batched"


def test_a_lowered_threshold_batches_what_would_fit_one_call():
    lowered = Settings(max_input_chars=100, batched=True, batched_above=50, batched_max=400)
    assert select(_bill(50), "lektor", lowered) == "global"
    assert select(_bill(51), "lektor", lowered) == "batched"


def test_a_forced_pipeline_is_used_as_is():
    forced_global = Settings(max_input_chars=100, mode="global", batched=True)
    assert select(_bill(400), "lektor", forced_global) == "too_long"
    assert select(_bill(100), "lektor", forced_global) == "global"
    forced_batched = Settings(max_input_chars=100, mode="batched", batched_max=400)
    assert select(_bill(10), "lektor", forced_batched) == "batched"
    assert select(_bill(1000), "lektor", forced_batched) == "batched"


def test_an_unknown_mode_or_pass_raises():
    import pytest

    with pytest.raises(ValueError):
        select(_bill(10), "lektor", Settings(100, mode="batchd"))
    with pytest.raises(ValueError):
        select(_bill(10), "reviewer", LIMIT)
