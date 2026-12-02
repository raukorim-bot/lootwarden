import pytest

from app.rules import Rules, bonus_for, streak


def test_exponential_bonus_doubles_then_caps():
    rules = Rules(formula="exponential", base=5, ratio=2, cap=80)
    assert [bonus_for(n, rules) for n in range(0, 8)] == [0, 5, 10, 20, 40, 80, 80, 80]


def test_no_cap_when_zero():
    assert bonus_for(6, Rules(base=5, ratio=2, cap=0)) == 160


def test_linear_and_steps():
    assert [bonus_for(n, Rules(formula="linear", increment=10, cap=0)) for n in (1, 2, 3)] == [10, 20, 30]
    steps = Rules(formula="steps", steps="5, 15;40", cap=0)
    assert [bonus_for(n, steps) for n in (1, 2, 3, 4)] == [5, 15, 40, 40]


def test_duplicate_tokens_double_the_bonus_only_in_double_mode():
    assert bonus_for(2, Rules(duplicate_effect="double", cap=0), tokens=2) == 20
    assert bonus_for(2, Rules(duplicate_effect="label", cap=0), tokens=2) == 10
    assert bonus_for(5, Rules(duplicate_effect="double", cap=80), tokens=2) == 80


def test_streak_counts_failures_and_resets_on_win():
    rules = Rules()
    assert streak(["failed", "failed", "failed"], rules) == 3
    assert streak(["failed", "failed", "won", "failed"], rules) == 1
    assert streak(["failed", "held", "failed"], rules) == 2


def test_change_of_reserve_resets_or_banks():
    assert streak(["failed", "failed", "changed"], Rules(on_change="reset")) == 0
    assert streak(["failed", "failed", "changed", "failed"], Rules(on_change="bank")) == 3


def test_absences_tolerated():
    two = Rules(absences_tolerated=2)
    assert streak(["failed", "absent", "absent", "failed"], two) == 2
    assert streak(["failed", "absent", "absent", "absent", "failed"], two) == 1
    assert streak(["failed"] + ["absent"] * 9, Rules(absences_tolerated=-1)) == 1
    assert streak(["failed", "absent"], Rules(absences_tolerated=0)) == 0


def test_invalid_rules_are_refused():
    with pytest.raises(ValueError):
        Rules(tokens_per_raid=0)
    with pytest.raises(ValueError):
        Rules(steps="5,abc")
