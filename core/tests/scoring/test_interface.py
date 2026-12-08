"""The scoring shapes are frozen."""

import dataclasses

import pytest

from notinspec.scoring import (
    Calibration,
    CalibrationStep,
    ItemOutcome,
    ModelScore,
    ReferenceItem,
    RunScore,
)


def test_shapes_are_frozen() -> None:
    item = ItemOutcome("i1", "L3", "copy", "A", 1.0, 3, 0.0, 3.0, 3)
    with pytest.raises(dataclasses.FrozenInstanceError):
        item.correct = 2.0  # type: ignore[misc]
    ref = ReferenceItem("L0", None, 2.0, 3, 0.5)
    model = ModelScore("m", "base", None, None, None, {}, 0, 0)
    run = RunScore((model,), None, None, None, False, False)
    assert (ref.chance, run.models[0].model) == (0.5, "m")


def test_calibration_shapes_are_frozen() -> None:
    step = CalibrationStep(run_id=7, e=-0.1, se=0.05)
    with pytest.raises(dataclasses.FrozenInstanceError):
        step.e = 0.0  # type: ignore[misc]
    calibration = Calibration(m=0.0, s=0.1, steps=20)
    assert (step.run_id, calibration.steps) == (7, 20)
