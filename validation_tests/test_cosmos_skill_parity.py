"""Sentinel's daily scores against `cosmos-skill` on its full cached week, 2026-11-22 to 11-28.

Run with pytest from the project root, naming the tool's folder (the CHILL backend repository's
`backend/tools/cosmos-skill`, with its `data/his` and `data/noaa` caches):

    COSMOS_SKILL_TOOL_DIR=/path/to/cosmos-skill python -m pytest -s \
        validation_tests/test_cosmos_skill_parity.py

Without the variable the test is skipped, because the 149 station files (134 MB) are not in this
repository. `test_cosmos_skill_job.py` holds the same comparison on a fixture subset. Here
`skill.py` itself is imported and run on each day's files, so the reference is live, and the
station files and NOAA replies come from the tool's own cache with no request sent.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import date
from pathlib import Path

import pytest
from cosmos_skill_support import FIXTURES, TOLERANCE_M, FakeNoaa, make_client, make_k2
from cosmos_skill_support import max_difference_m as _max_difference_m

from backend.cosmos_skill.job import score_day

TOOL_DIR = Path(os.environ.get("COSMOS_SKILL_TOOL_DIR", "/nonexistent"))
README_PAIRS = 35_777  # the pairs of 2026-11-29's run over the whole week, in its README

pytestmark = pytest.mark.skipif(
    not (TOOL_DIR / "skill.py").exists(), reason="COSMOS_SKILL_TOOL_DIR is not set"
)

gauges = ("9414290", "9414523", "9414750", "9414863", "9415020", "9415102", "9415144")


def test_every_cached_day_matches_the_live_reference_within_one_millimeter(tmp_path: Path) -> None:
    sys.path.insert(0, str(FIXTURES))
    from skill_reference import load_skill, reference_scores  # noqa: PLC0415  # path set above

    skill = load_skill(TOOL_DIR)
    his, noaa_dir = TOOL_DIR / "data" / "his", TOOL_DIR / "data" / "noaa"
    noaa = FakeNoaa(noaa_dir=noaa_dir)
    worst, total, days = 0.0, 0, 0
    for folder in sorted((his / "2026").iterdir()):
        files = sorted(folder.glob("forecast_*_his.nc"))
        day = date(2026, int(folder.name[:2]), int(folder.name[2:]))
        want = reference_scores(skill, files, noaa_dir, "20261122", "20261129")
        got = asyncio.run(score_day(day, make_k2(his), make_client(noaa, tmp_path), gauges))
        assert got.status == "ok", got.reason
        assert got.cycles == want["cycles"]
        diff = _max_difference_m(got, want)
        print(
            f"{day}: {got.cycles:3d} cycles {want['overall']['n']:6d} pairs "
            f"largest difference {diff * 1000:.2e} mm"
        )
        worst = max(worst, diff)
        total += want["overall"]["n"]
        days += 1
    print(f"{days} days, {total} pairs, largest difference {worst * 1000:.2e} mm")
    assert days == 7
    assert total == README_PAIRS
    assert worst < TOLERANCE_M
