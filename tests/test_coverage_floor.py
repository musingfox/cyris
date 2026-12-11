"""The coverage floor: each of line and branch coverage fails on its own."""

import importlib
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_SCRIPTS = str(Path(__file__).parent.parent / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
floor = importlib.import_module("coverage_floor")


def _report(line: float, branch: float) -> str:
    return f'<coverage line-rate="{line}" branch-rate="{branch}"><packages/></coverage>'


def _write(tmp_path: Path, line: float, branch: float) -> list[str]:
    path = tmp_path / "coverage.xml"
    path.write_text(_report(line, branch), encoding="utf-8")
    return ["coverage_floor.py", str(path)]


def test_both_at_their_floors_pass(tmp_path):
    line, branch = floor.FLOORS["line-rate"], floor.FLOORS["branch-rate"]
    assert floor.main(_write(tmp_path, line, branch)) == 0


@pytest.mark.parametrize("low", ["line-rate", "branch-rate"])
def test_either_one_under_its_floor_fails_alone(tmp_path, capsys, low):
    rates = {rate: 1.0 for rate in floor.FLOORS}
    rates[low] = floor.FLOORS[low] - 0.0001
    assert floor.main(_write(tmp_path, rates["line-rate"], rates["branch-rate"])) == 1
    assert capsys.readouterr().err.startswith(low)
