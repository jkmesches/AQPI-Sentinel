"""Rebuild the cosmos-skill fixtures from the tool's cached data.

    uv run --no-project --python 3.12 --with netCDF4==1.7.2 --with numpy==2.4.5 \
      python validation_tests/fixtures/cosmos_skill/make_fixtures.py TOOL_DIR

TOOL_DIR is `backend/tools/cosmos-skill` of the CHILL backend repository. The script copies the
station files of DAYS with only the CO-OPS stations and one USGS station kept, writes each
station's cached CO-OPS replies trimmed to the days the fixtures reach, and runs `skill.py` on the
copies to write `expected.json`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import netCDF4
import numpy as np
from skill_reference import load_skill, reference_scores

HERE = Path(__file__).resolve().parent
DAYS = ("1122", "1128")
KEEP_PREFIXES = ("coops_", "USGS_11012500")
DATE_RANGE = ("20261122", "20261129")
NAME_LEN = 32


def shrink(source: Path, target: Path) -> None:
    """Write a classic NetCDF file with the time axis and the kept stations' water levels."""
    with netCDF4.Dataset(source) as src:
        raw = np.ma.asarray(src.variables["station_name"][...])
        names = [b"".join(row.compressed()).decode().strip() for row in raw]
        keep = [i for i, n in enumerate(names) if n.startswith(KEEP_PREFIXES)]
        times = src.variables["time"]
        level = src.variables["waterlevel"][:, keep]
        target.parent.mkdir(parents=True, exist_ok=True)
        with netCDF4.Dataset(target, "w", format="NETCDF3_CLASSIC") as out:
            _ = out.createDimension("time", None)
            _ = out.createDimension("name_len", NAME_LEN)
            _ = out.createDimension("stations", len(keep))
            # Created in the model's own order, with `time` after `waterlevel` in each record,
            # so a file cut short loses its time stamps before it loses any water level.
            n_out = out.createVariable("station_name", "S1", ("stations", "name_len"))
            n_out[:] = netCDF4.stringtochar(
                np.array([names[i] for i in keep], dtype=f"S{NAME_LEN}")
            )
            w_out = out.createVariable("waterlevel", "f8", ("time", "stations"), fill_value=-999.0)
            w_out.units = "m"
            t_out = out.createVariable("time", "f8", ("time",))
            t_out.units = times.units
            w_out[:] = level
            t_out[:] = times[:]


def trim_reply(source: Path, target: Path) -> None:
    """Copy a CO-OPS reply with only the rows of the days the fixtures reach."""
    text = source.read_text()
    doc = json.loads(text)
    key = "data" if "data" in doc else "predictions" if "predictions" in doc else None
    if key is not None:
        doc[key] = [
            r
            for r in doc[key]
            if r["t"][:10] in ("2026-11-22", "2026-11-23", "2026-11-28", "2026-11-29")
        ]
    target.parent.mkdir(parents=True, exist_ok=True)
    _ = target.write_text(json.dumps(doc, separators=(",", ":")))


def main(tool_dir: Path) -> None:
    """Build the fixtures from the tool folder."""
    data = tool_dir / "data"
    for day in DAYS:
        for source in sorted((data / "his" / "2026" / day).glob("forecast_*_his.nc")):
            shrink(source, HERE / "his" / "2026" / day / source.name)
    for source in sorted((data / "noaa").glob("*.json")):
        trim_reply(source, HERE / "noaa" / source.name)
    skill = load_skill(tool_dir)
    expected = {}
    for day in DAYS:
        files = sorted((HERE / "his" / "2026" / day).glob("forecast_*_his.nc"))
        expected[f"2026{day}"] = reference_scores(
            skill, files, HERE / "noaa", *DATE_RANGE
        )
    _ = (HERE / "expected.json").write_text(json.dumps(expected, indent=1))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
