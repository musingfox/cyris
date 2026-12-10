"""Fail when the suite's line or branch coverage falls below its floor.

coverage's own `fail_under` checks one number that mixes lines and branches; this checks each,
from the Cobertura XML that `scripts/check.sh` has pytest write. New code without tests is caught
by the diff-coverage step beside it, not here: these floors only stop a large loss.
"""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

# grade A: about 1.5 points under what origin/main measured on 2026-12-11 (line 96.53, branch
# 95.28) once the e2e subprocesses counted, so ordinary drift passes and a large loss does not.
FLOORS = {"line-rate": 0.95, "branch-rate": 0.94}


def shortfalls(report: str) -> list[str]:
    totals = ET.fromstring(report).attrib
    return [
        f"{rate} {float(totals[rate]):.2%} is under its floor {floor:.0%}"
        for rate, floor in FLOORS.items()
        if float(totals[rate]) < floor
    ]


def main(argv: list[str]) -> int:
    problems = shortfalls(Path(argv[1]).read_text(encoding="utf-8"))
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
