"""Pair forecast values with observations and score them. Pure: no files, no network, no clock.

The pairing and the statistics follow `backend/tools/cosmos-skill/skill.py`, so the same
station files and observations give the same numbers: a forecast value pairs with an
observation and a tide prediction at the same Unix minute, the lead time is the hours since
the cycle's start, and the error is forecast (or prediction) minus observed, in meters.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, TypeAlias

import numpy as np
import numpy.typing as npt

FloatArray: TypeAlias = npt.NDArray[np.float64]
IntArray: TypeAlias = npt.NDArray[np.int64]

# Half-open bands of lead time in hours, as cosmos-skill reports them.
LEAD_BANDS_H: Final[tuple[tuple[int, int], ...]] = ((0, 4), (4, 8), (8, 12), (12, 16), (16, 21))


@dataclass(frozen=True)
class MinuteSeries:
    """Values at Unix minutes, sorted by minute with one value per minute."""

    minutes: IntArray
    values: FloatArray

    @classmethod
    def from_mapping(cls, by_minute: dict[int, float]) -> MinuteSeries:
        """Build a series from a minute-to-value mapping.

        Args:
            by_minute: Unix minute to value.

        Returns:
            The series, sorted by minute.
        """
        keys = sorted(by_minute)
        return cls(
            np.array(keys, dtype=np.int64),
            np.array([by_minute[key] for key in keys], dtype=np.float64),
        )


@dataclass(frozen=True)
class PairBlock:
    """Matched values, one entry per forecast value that has an observation and a prediction."""

    forecast: FloatArray
    observed: FloatArray
    predicted: FloatArray
    lead_h: FloatArray

    @property
    def size(self) -> int:
        """Number of pairs."""
        return int(self.forecast.size)


EMPTY_BLOCK: Final = PairBlock(
    np.empty(0, dtype=np.float64),
    np.empty(0, dtype=np.float64),
    np.empty(0, dtype=np.float64),
    np.empty(0, dtype=np.float64),
)


@dataclass(frozen=True)
class ErrorStats:
    """Bias, RMSE, standard deviation and 95th percentile of |error|, in meters."""

    bias: float
    rmse: float
    sd: float
    p95: float


@dataclass(frozen=True)
class PairScores:
    """The model's and the tide prediction's error statistics over the same `n` pairs."""

    n: int
    model: ErrorStats
    tide: ErrorStats


@dataclass(frozen=True)
class LeadBand:
    """The scores of the pairs whose lead time is in `[low_h, high_h)`, None with no pairs."""

    low_h: int
    high_h: int
    scores: PairScores | None


def _lookup(series: MinuteSeries, minutes: IntArray) -> tuple[npt.NDArray[np.bool_], FloatArray]:
    """Find each of `minutes` in `series`: a hit mask and the value where there is a hit."""
    if series.minutes.size == 0:
        return np.zeros(minutes.shape, dtype=np.bool_), np.zeros(minutes.shape, dtype=np.float64)
    index = np.minimum(np.searchsorted(series.minutes, minutes), series.minutes.size - 1)
    return series.minutes[index] == minutes, series.values[index]


def pair_cycle(
    cycle_minute: int,
    minutes: IntArray,
    forecast: FloatArray,
    observed: MinuteSeries,
    predicted: MinuteSeries,
) -> PairBlock:
    """Pair one gauge's forecast values from one cycle with the observations.

    Args:
        cycle_minute: The Unix minute the cycle starts at, the zero of the lead time.
        minutes: The Unix minute of each forecast step.
        forecast: The forecast water level per step in meters, NaN where there is none.
        observed: NOAA's observed water level.
        predicted: NOAA's tide prediction.

    Returns:
        The pairs, in step order.

    Raises:
        ValueError: When `minutes` and `forecast` differ in shape.
    """
    if minutes.shape != forecast.shape:
        raise ValueError(f"minutes {minutes.shape} and forecast {forecast.shape} differ in shape")
    hit_obs, obs_values = _lookup(observed, minutes)
    hit_pred, pred_values = _lookup(predicted, minutes)
    keep = np.isfinite(forecast) & hit_obs & hit_pred
    return PairBlock(
        forecast[keep],
        obs_values[keep],
        pred_values[keep],
        (minutes[keep] - cycle_minute) / 60,
    )


def join_blocks(blocks: list[PairBlock]) -> PairBlock:
    """Concatenate pair blocks in order.

    Args:
        blocks: The blocks to join, possibly none.

    Returns:
        One block, empty for no blocks.
    """
    if not blocks:
        return EMPTY_BLOCK
    return PairBlock(
        np.concatenate([b.forecast for b in blocks]),
        np.concatenate([b.observed for b in blocks]),
        np.concatenate([b.predicted for b in blocks]),
        np.concatenate([b.lead_h for b in blocks]),
    )


def error_stats(errors: FloatArray) -> ErrorStats:
    """Compute the statistics of an error array.

    Args:
        errors: Forecast minus observed in meters, at least one value, all finite.

    Returns:
        Bias (mean), RMSE, the population standard deviation, and the 95th percentile
        (linear interpolation) of the absolute error.

    Raises:
        ValueError: For an empty array or a non-finite value.
    """
    if errors.size == 0:
        raise ValueError("no errors to score")
    if not bool(np.all(np.isfinite(errors))):
        raise ValueError("errors must be finite")
    return ErrorStats(
        bias=float(errors.mean()),
        rmse=float(np.sqrt(np.mean(errors**2))),
        sd=float(errors.std()),
        p95=float(np.percentile(np.abs(errors), 95)),
    )


def score_block(block: PairBlock) -> PairScores | None:
    """Score a block of pairs.

    Args:
        block: The matched values.

    Returns:
        The model's and the tide prediction's statistics, or None for an empty block.
    """
    if block.size == 0:
        return None
    return PairScores(
        n=block.size,
        model=error_stats(block.forecast - block.observed),
        tide=error_stats(block.predicted - block.observed),
    )


def score_by_lead(block: PairBlock) -> list[LeadBand]:
    """Score a block in each lead-time band.

    Args:
        block: The matched values of every gauge.

    Returns:
        One entry per band of `LEAD_BANDS_H`, with None scores for a band with no pairs.
    """
    bands: list[LeadBand] = []
    for low, high in LEAD_BANDS_H:
        keep = (block.lead_h >= low) & (block.lead_h < high)
        part = PairBlock(
            block.forecast[keep], block.observed[keep], block.predicted[keep], block.lead_h[keep]
        )
        bands.append(LeadBand(low, high, score_block(part)))
    return bands
