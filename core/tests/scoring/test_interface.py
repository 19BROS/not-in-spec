"""The scoring shapes are frozen."""

import dataclasses

import pytest

from notinspec.scoring import ItemOutcome, ModelScore, ReferenceItem, RunScore


def test_shapes_are_frozen() -> None:
    item = ItemOutcome("i1", "L3", "copy", "A", 1.0, 3, 0.0, 3.0, 3)
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.correct = 2.0  # type: ignore[misc]
    ref = ReferenceItem("L0", None, 2.0, 3, 0.5)
    model = ModelScore("m", "base", None, None, None, {}, 0, 0)
    run = RunScore((model,), None, None, None, False, False)
    assert (ref.chance, run.models[0].model) == (0.5, "m")
