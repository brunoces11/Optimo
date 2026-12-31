"""Canonical Deribit candle intervals, source resolutions, and UTC anchors."""

from __future__ import annotations


# API resolution, source-candle seconds, source candles per output candle,
# and UTC offset of each output bucket. Daily and weekly bars follow Deribit's
# 08:00 UTC session boundary.
DERIBIT_RESOLUTIONS: dict[str, tuple[str, int, int, int]] = {
    '1M': ('1', 60, 1, 0), '3M': ('3', 180, 1, 0),
    '5M': ('5', 300, 1, 0), '10M': ('10', 600, 1, 0),
    '15M': ('15', 900, 1, 0), '30M': ('30', 1800, 1, 0),
    '1H': ('60', 3600, 1, 0), '2H': ('120', 7200, 1, 0),
    '4H': ('60', 3600, 4, 0), '8H': ('60', 3600, 8, 0),
    '12H': ('60', 3600, 12, 0), '1D': ('1D', 86400, 1, 28800),
    '1W': ('1D', 86400, 7, 374400),
}

BACKTEST_RESOLUTIONS = ('1M', '3M', '5M', '10M', '15M', '30M', '1H', '2H', '4H', '8H', '1D', '1W')
HISTORY_CACHE_RESOLUTIONS = ('15M', '30M', '1H', '2H', '4H')
REQUESTED_HISTORY_RESOLUTIONS = HISTORY_CACHE_RESOLUTIONS
HISTORY_WINDOW_DAYS = 183
# Deribit limits chart responses to 5000 candles; leave room for boundary rounding.
MAX_BASE_CANDLES = 4995


def interval_seconds(resolution: str) -> int:
    """Return the output-candle duration for a supported Deribit interval."""
    api_resolution, source_seconds, group_size, _ = DERIBIT_RESOLUTIONS[resolution]
    del api_resolution
    return source_seconds * group_size


def interval_offset_seconds(resolution: str) -> int:
    return DERIBIT_RESOLUTIONS[resolution][3]


def floor_interval(timestamp_ms: int, resolution: str) -> int:
    step_ms = interval_seconds(resolution) * 1000
    offset_ms = interval_offset_seconds(resolution) * 1000
    return ((timestamp_ms - offset_ms) // step_ms) * step_ms + offset_ms


def ceil_interval(timestamp_ms: int, resolution: str) -> int:
    floor = floor_interval(timestamp_ms, resolution)
    return floor if floor == timestamp_ms else floor + interval_seconds(resolution) * 1000
