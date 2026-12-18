"""The review-process design states the recorded timing contract the runners implement."""
from pathlib import Path

from vitr import runners

DESIGN = Path(__file__).resolve().parents[1] / "Vault/docs/design/review-process.md"


def test_design_states_per_target_and_per_test_timing():
    text = DESIGN.read_text(encoding="utf-8")
    assert "Every target's recorded outcome carries `seconds`" in text
    assert "`vitr test` or `vitr check` record names its slow targets without a rerun" in text
    assert "`--durations=20 --durations-min=1.0`" in text
    assert runners.DURATIONS == ("--durations=20", "--durations-min=1.0")
