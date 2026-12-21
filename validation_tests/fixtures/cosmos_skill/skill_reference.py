"""Run the offline tool `cosmos-skill` on a set of station files and return its numbers.

The tool's own `fetch` and `pairs_for` do the reading and the pairing, so what comes back is
what `skill.py` computes. Only the statistics are redone here, in meters at full precision,
because the tool prints them in centimeters to one decimal.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np

# The lead-time bands skill.py reports.
LEAD_BANDS_H = ((0, 4), (4, 8), (8, 12), (12, 16), (16, 21))


def load_skill(tool_dir: Path) -> ModuleType:
    """Import `skill.py` from the cosmos-skill tool folder.

    Args:
        tool_dir: The folder holding `skill.py`.

    Returns:
        The module.
    """
    spec = importlib.util.spec_from_file_location("cosmos_skill_reference", tool_dir / "skill.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {tool_dir / 'skill.py'}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look the module up by name
    spec.loader.exec_module(module)
    return module


def _stats(errors: np.ndarray) -> dict[str, float]:
    """The four numbers skill.py prints, in meters."""
    return {
        "bias": float(errors.mean()),
        "rmse": float(np.sqrt(np.mean(errors**2))),
        "sd": float(errors.std()),
        "p95": float(np.percentile(np.abs(errors), 95)),
    }


def _both(pairs: list[Any]) -> dict[str, Any]:
    model = np.array([p.forecast - p.observed for p in pairs])
    tide = np.array([p.predicted - p.observed for p in pairs])
    return {"n": len(pairs), "model": _stats(model), "tide": _stats(tide)}


def reference_scores(
    skill: ModuleType, files: list[Path], noaa_dir: Path, start: str, end: str
) -> dict[str, Any]:
    """Score station files the way `skill.py` does.

    Args:
        skill: The module from `load_skill`.
        files: The station files to score.
        noaa_dir: The tool's cache folder of CO-OPS replies.
        start: First day of the cached range, YYYYMMDD.
        end: Last day of the cached range, YYYYMMDD.

    Returns:
        `cycles`, `overall`, `gauges` (by CO-OPS id) and `by_lead` (a list of bands).
    """
    _, _, names, _ = skill.read_his(files[0])
    noaa: dict[str, Any] = {}
    for name in names:
        if name.startswith("coops_"):
            station = name.removeprefix("coops_")
            observed = skill.fetch(station, "water_level", start, end, noaa_dir)
            predicted = skill.fetch(station, "predictions", start, end, noaa_dir)
            if observed and predicted:
                noaa[name] = (observed, predicted)
    pairs = [pair for path in files for pair in skill.pairs_for(path, noaa)]
    gauges = {
        name.removeprefix("coops_"): _both([p for p in pairs if p.station == name])
        for name in sorted(noaa)
    }
    bands = []
    for low, high in LEAD_BANDS_H:
        band = [p for p in pairs if low <= p.lead_h < high]
        bands.append({"low_h": low, "high_h": high, **_both(band)})
    return {
        "cycles": len({p.cycle for p in pairs}),
        "overall": _both(pairs),
        "gauges": gauges,
        "by_lead": bands,
    }
