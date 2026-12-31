"""Pesquisa descritiva de amplitudes destacadas do BTC-PERPETUAL na Deribit.

O comando coleta e relata dados somente quando executado explicitamente. A
importação deste módulo não acessa a rede nem grava arquivos.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics
from typing import Any

from tempo_real import pagina_atual


HOUR = 3_600
QUARTER_HOUR = 900
HOURS_IN_REFERENCE = 480
QUARTERS_IN_REFERENCE = 1_920
MAX_WINDOW_HOURS = 8
Z_THRESHOLD = 2.0
VOLUME_SPIKE_MULTIPLE = 2.0
VOLUME_REFERENCE_HOURS = 20
REFLEX_HOURS = 4
REFERENCE_EXAMPLES = {
    "A": (int(datetime(2026, 12, 22, 18, tzinfo=timezone.utc).timestamp()),
          int(datetime(2026, 12, 22, 23, tzinfo=timezone.utc).timestamp())),
    "B": (int(datetime(2026, 12, 30, 21, tzinfo=timezone.utc).timestamp()),
          int(datetime(2026, 12, 31, 2, tzinfo=timezone.utc).timestamp())),
}


def parse_utc(value: str) -> int:
    """Parse an ISO timestamp with an explicit UTC offset into epoch seconds."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError) as exc:
        raise ValueError(f"Horário ISO inválido: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError("Os horários precisam declarar UTC (Z ou +00:00).")
    timestamp = int(parsed.timestamp())
    if timestamp % HOUR:
        raise ValueError("Início e fim da pesquisa precisam estar alinhados à hora UTC.")
    return timestamp


def _validate_candles(candles: list[dict[str, Any]], step: int) -> None:
    if not candles:
        raise ValueError("A série de candles está vazia.")
    prior_time: int | None = None
    for position, candle in enumerate(candles):
        timestamp = candle.get("time")
        if type(timestamp) is not int or timestamp % step:
            raise ValueError(f"Timestamp inválido ou desalinhado no candle {position}.")
        if prior_time is not None and timestamp != prior_time + step:
            raise ValueError(f"Lacuna ou duplicata entre {prior_time} e {timestamp}.")
        values = [candle.get(name) for name in ("open", "high", "low", "close")]
        if any(not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError(f"OHLC inválido no candle {position}.")
        opening, high, low, close = values
        if not low <= min(opening, close) <= max(opening, close) <= high:
            raise ValueError(f"OHLC inconsistente no candle {position}.")
        volume = candle.get("volume")
        if volume is not None and (not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume < 0):
            raise ValueError(f"Volume inválido no candle {position}.")
        prior_time = timestamp


def collect_interval(resolution: str, start: int, end: int) -> list[dict[str, Any]]:
    """Collect [start,end) and enough earlier bars for its rolling reference."""
    if resolution not in {"1H", "15M"}:
        raise ValueError("A pesquisa aceita apenas 1H e 15M.")
    step = HOUR if resolution == "1H" else QUARTER_HOUR
    reference = HOURS_IN_REFERENCE if resolution == "1H" else QUARTERS_IN_REFERENCE
    max_duration = MAX_WINDOW_HOURS if resolution == "1H" else 1
    if start < 0 or end <= start or start % HOUR or end % HOUR:
        raise ValueError("O intervalo precisa ser crescente e alinhado à hora UTC.")
    # The oldest reference window also needs the close immediately before it.
    required_start = start - (reference + max_duration + 1) * step
    version: str | None = None
    before: int | None = end
    pages: list[list[dict[str, Any]]] = []
    oldest_seen: int | None = None
    while before is not None and (oldest_seen is None or oldest_seen > required_start):
        page = pagina_atual(resolution, limit=1_900, before=before, version=version)
        version = page["version"]
        bars = page["candles"]
        if not bars:
            raise ValueError(f"Deribit não retornou dados suficientes em {resolution} antes de {before}.")
        pages.append(bars)
        oldest_seen = bars[0]["time"]
        next_before = page.get("next_before")
        if next_before is None or next_before >= before:
            if oldest_seen > required_start:
                raise ValueError(f"Paginação Deribit terminou antes do aquecimento necessário em {resolution}.")
            break
        before = next_before
    candles_by_time = {bar["time"]: bar for page in pages for bar in page}
    candles = [candles_by_time[timestamp] for timestamp in sorted(candles_by_time)
               if required_start <= timestamp < end]
    _validate_candles(candles, step)
    if candles[0]["time"] > required_start or candles[-1]["time"] + step < end:
        raise ValueError(f"Cobertura incompleta no intervalo solicitado em {resolution}.")
    return candles


def _range_percent(candles: list[dict[str, Any]], start: int, duration: int) -> float:
    """Range percentage for candles[start:start+duration], based on prior close."""
    if duration < 1 or start < 1 or start + duration > len(candles):
        raise ValueError("Janela sem candles ou fechamento-base anterior.")
    prior_close = candles[start - 1]["close"]
    high = max(candle["high"] for candle in candles[start:start + duration])
    low = min(candle["low"] for candle in candles[start:start + duration])
    return 100.0 * (high - low) / prior_close


def score_window(candles: list[dict[str, Any]], start: int, duration: int,
                 reference_count: int) -> dict[str, float | None] | None:
    """Compare a window with same-duration windows ending before its start."""
    if start < reference_count + duration or start + duration > len(candles):
        return None
    values = [_range_percent(candles, start - offset - duration, duration)
              for offset in range(reference_count)]
    mean = statistics.fmean(values)
    deviation = statistics.pstdev(values)
    amplitude = _range_percent(candles, start, duration)
    if deviation == 0:
        return {"amplitude_pct": amplitude, "reference_mean_pct": mean,
                "reference_stddev_pct": deviation, "z_score": None}
    return {"amplitude_pct": amplitude, "reference_mean_pct": mean,
            "reference_stddev_pct": deviation, "z_score": (amplitude - mean) / deviation}


def scan_windows(candles: list[dict[str, Any]], period_start: int, period_end: int,
                 *, resolution: str = "1H") -> list[dict[str, Any]]:
    """Return every statistically highlighted window wholly inside the period."""
    step = HOUR if resolution == "1H" else QUARTER_HOUR if resolution == "15M" else None
    reference = HOURS_IN_REFERENCE if resolution == "1H" else QUARTERS_IN_REFERENCE if resolution == "15M" else None
    max_duration = MAX_WINDOW_HOURS if resolution == "1H" else 1
    if step is None or reference is None:
        raise ValueError("Resolução precisa ser 1H ou 15M.")
    _validate_candles(candles, step)
    index_by_time = {bar["time"]: index for index, bar in enumerate(candles)}
    results = []
    for start_time in range(period_start, period_end, step):
        start_index = index_by_time.get(start_time)
        if start_index is None:
            raise ValueError(f"Falta candle em {start_time} na série {resolution}.")
        durations = range(1, max_duration + 1)
        for duration in durations:
            end_time = start_time + duration * step
            if end_time > period_end:
                continue
            score = score_window(candles, start_index, duration, reference)
            if score is None:
                raise ValueError(f"Aquecimento insuficiente para {resolution} em {start_time}.")
            if score["z_score"] is None or score["z_score"] <= Z_THRESHOLD:
                continue
            window = candles[start_index:start_index + duration]
            results.append({
                "resolution": resolution, "start": start_time, "end": end_time, "duration": duration,
                "high": max(bar["high"] for bar in window),
                "low": min(bar["low"] for bar in window),
                "volume_mean": (statistics.fmean(bar["volume"] for bar in window)
                                if all(bar.get("volume") is not None for bar in window) else None),
                **score,
            })
    results.sort(key=lambda row: (row["start"], row["duration"], row["end"]))
    for number, row in enumerate(results, start=1):
        row["candidate_id"] = f"C{number:05d}"
        row["reference_example"] = next((name for name, bounds in REFERENCE_EXAMPLES.items()
                                          if (row["start"], row["end"]) == bounds), None)
    return results


def select_representatives(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Greedily select strongest nonoverlapping windows and retain all links."""
    ordered = sorted(candidates, key=lambda row: (-row["z_score"], -row["amplitude_pct"],
                                                   row["duration"], row["start"]))
    selected: list[dict[str, Any]] = []
    representative_for: dict[str, str] = {}
    for candidate in ordered:
        overlaps = [row for row in selected if candidate["start"] < row["end"]
                    and row["start"] < candidate["end"]]
        if overlaps:
            representative_for[candidate["candidate_id"]] = overlaps[0]["candidate_id"]
        else:
            selected.append(candidate)
            representative_for[candidate["candidate_id"]] = candidate["candidate_id"]
    selected.sort(key=lambda row: (row["start"], row["end"], row["candidate_id"]))
    representative_ids = {row["candidate_id"]: f"M{index:04d}"
                          for index, row in enumerate(selected, start=1)}
    representative_rows = []
    for candidate in selected:
        representative_id = representative_ids[candidate["candidate_id"]]
        linked = [row for row in candidates
                  if representative_for[row["candidate_id"]] == candidate["candidate_id"]]
        representative_rows.append({**candidate, "id": representative_id,
                                    "overlapping_candidates": len(linked)})
    candidate_rows = [{**row, "representative_id": representative_ids[representative_for[row["candidate_id"]]],
                       "selected": representative_for[row["candidate_id"]] == row["candidate_id"]}
                      for row in candidates]
    return representative_rows, candidate_rows


def count_subhour(candles_15m: list[dict[str, Any]], period_start: int,
                  period_end: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Return 15m events and complete hourly buckets with event counts."""
    events = scan_windows(candles_15m, period_start, period_end, resolution="15M")
    events_by_time: dict[int, list[dict[str, Any]]] = {}
    for event in events:
        hour = event["start"] - event["start"] % HOUR
        events_by_time.setdefault(hour, []).append(event)
    hourly = []
    index_by_time = {bar["time"]: index for index, bar in enumerate(candles_15m)}
    for hour in range(period_start, period_end, HOUR):
        indexes = [index_by_time.get(hour + offset * QUARTER_HOUR) for offset in range(4)]
        if any(index is None for index in indexes):
            raise ValueError(f"Hora sem os quatro candles de 15M: {hour}.")
        matches = events_by_time.get(hour, [])
        hourly.append({"hour": hour, "complete": True,
                       "highlighted_15m_count": len(matches),
                       "has_internal_highlight": bool(matches),
                       "candidate_ids": [event["candidate_id"] for event in matches]})
    return hourly, events


def _volume_spikes(candles: list[dict[str, Any]], start_index: int,
                   end_index: int) -> list[dict[str, Any]]:
    spikes = []
    for index in range(max(VOLUME_REFERENCE_HOURS, start_index - 4),
                       min(len(candles), end_index + 4)):
        prior = candles[index - VOLUME_REFERENCE_HOURS:index]
        volume = candles[index].get("volume")
        if len(prior) == VOLUME_REFERENCE_HOURS and volume is not None \
                and all(bar.get("volume") is not None for bar in prior):
            mean = statistics.fmean(bar["volume"] for bar in prior)
            if mean > 0 and volume > VOLUME_SPIKE_MULTIPLE * mean:
                phase = "before" if index < start_index else "during" if index < end_index else "after"
                spikes.append({"time_utc": _iso(candles[index]["time"]),
                               "phase": phase, "volume": volume,
                               "ratio_to_prior_20h": volume / mean})
    return spikes


def _volume_context(candles: list[dict[str, Any]], start_index: int,
                    end_index: int) -> dict[str, float | None]:
    window = candles[start_index:end_index]
    prior = candles[max(0, start_index - VOLUME_REFERENCE_HOURS):start_index]
    if (len(prior) != VOLUME_REFERENCE_HOURS
            or not all(bar.get("volume") is not None for bar in (*prior, *window))):
        return {"volume_mean_window": None, "volume_mean_prior_20h": None,
                "volume_ratio_window_prior_20h": None}
    current_mean = statistics.fmean(bar["volume"] for bar in window)
    prior_mean = statistics.fmean(bar["volume"] for bar in prior)
    return {"volume_mean_window": current_mean, "volume_mean_prior_20h": prior_mean,
            "volume_ratio_window_prior_20h": current_mean / prior_mean if prior_mean > 0 else None}


def measure_reflex(candles: list[dict[str, Any]], event: dict[str, Any]) -> dict[str, Any]:
    """Describe the next four hourly candles without assigning a direction label."""
    by_time = {bar["time"]: bar for bar in candles}
    times = list(range(event["end"], event["end"] + REFLEX_HOURS * HOUR, HOUR))
    following = [by_time[timestamp] for timestamp in times if timestamp in by_time]
    result: dict[str, Any] = {"expected_hours": REFLEX_HOURS, "observed_hours": len(following),
                              "complete": len(following) == REFLEX_HOURS}
    if not following:
        return result
    result.update({"range_usd": max(bar["high"] for bar in following) - min(bar["low"] for bar in following),
                   "high": max(bar["high"] for bar in following),
                   "low": min(bar["low"] for bar in following),
                   "mean_bar_range_usd": statistics.fmean(bar["high"] - bar["low"] for bar in following),
                   "closes": [bar["close"] for bar in following],
                   "volume_mean": (statistics.fmean(bar["volume"] for bar in following)
                                   if all(bar.get("volume") is not None for bar in following) else None)})
    return result


def summarize(candles_1h: list[dict[str, Any]], candidates: list[dict[str, Any]],
              representatives: list[dict[str, Any]], hourly_subhour: list[dict[str, Any]],
              subhour_events: list[dict[str, Any]], period_start: int,
              period_end: int) -> dict[str, Any]:
    """Build separate counts and recurrence intervals for the requested views."""
    one_hour = [row for row in candidates if row["duration"] == 1]
    sorted_reps = sorted(representatives, key=lambda row: row["start"])
    move_gaps = [(right["start"] - left["start"]) // HOUR
                 for left, right in zip(sorted_reps, sorted_reps[1:])]
    highlighted_hours = [row["hour"] for row in hourly_subhour if row["has_internal_highlight"]]
    subhour_gaps = [(right - left) // HOUR for left, right in zip(highlighted_hours, highlighted_hours[1:])]
    def interval_stats(values: list[int]) -> dict[str, Any]:
        return {"count": len(values), "minimum_hours": min(values) if values else None,
                "median_hours": statistics.median(values) if values else None,
                "maximum_hours": max(values) if values else None}
    return {
        "instrument": "BTC-PERPETUAL", "source": "Deribit", "resolution_primary": "1H",
        "resolution_internal": "15M", "period_start_utc": period_start,
        "period_end_exclusive_utc": period_end, "z_threshold": Z_THRESHOLD,
        "hourly_highlighted_candles": len(one_hour),
        "hourly_window_candidates_before_deduplication": len(candidates),
        "representative_movements": len(representatives),
        "representatives_by_duration_hours": {str(duration): sum(row["duration"] == duration for row in representatives)
                                               for duration in range(1, MAX_WINDOW_HOURS + 1)},
        "hours_with_internal_15m_highlight": sum(row["has_internal_highlight"] for row in hourly_subhour),
        "highlighted_15m_candles": len(subhour_events),
        "movement_start_interval_hours": interval_stats(move_gaps),
        "internal_highlight_hour_interval_hours": interval_stats(subhour_gaps),
        "total_hours_in_period": (period_end - period_start) // HOUR,
        "hourly_rows": len(hourly_subhour),
    }


def _iso(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")


def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
                             for key, value in row.items()})


def run_research(start: int, end: int, output: Path) -> dict[str, Any]:
    """Collect, analyze and save one explicit historical interval."""
    if output.exists():
        raise FileExistsError(f"A pasta de saída já existe: {output}")
    candles_1h = collect_interval("1H", start, end)
    candles_15m = collect_interval("15M", start, end)
    candidates = scan_windows(candles_1h, start, end)
    representatives, candidate_rows = select_representatives(candidates)
    internal_hours, internal_events = count_subhour(candles_15m, start, end)
    index_by_time = {bar["time"]: index for index, bar in enumerate(candles_1h)}
    event_details = []
    for movement in representatives:
        start_index = index_by_time[movement["start"]]
        end_index = index_by_time[movement["end"] - HOUR] + 1
        detail = {**movement,
                  "volume_spike_timestamps": _volume_spikes(
                      candles_1h, start_index, end_index),
                  **_volume_context(candles_1h, start_index, end_index),
                  "reflex": measure_reflex(candles_1h, movement)}
        movement_range = movement["high"] - movement["low"]
        detail["reflex"]["range_ratio_to_movement"] = (
            detail["reflex"]["range_usd"] / movement_range
            if detail["reflex"].get("range_usd") is not None and movement_range > 0 else None)
        if (detail["reflex"].get("volume_mean") is not None
                and detail.get("volume_mean_window") is not None
                and detail["volume_mean_window"] > 0):
            detail["reflex"]["volume_ratio_to_movement"] = (
                detail["reflex"]["volume_mean"] / detail["volume_mean_window"])
        else:
            detail["reflex"]["volume_ratio_to_movement"] = None
        detail["start_utc"] = _iso(detail.pop("start"))
        detail["end_exclusive_utc"] = _iso(detail.pop("end"))
        event_details.append(detail)
    ordered_details = sorted(event_details, key=lambda row: row["start_utc"])
    for index, detail in enumerate(ordered_details):
        reflex_end = datetime.fromisoformat(detail["end_exclusive_utc"].replace("Z", "+00:00")).timestamp() + REFLEX_HOURS * HOUR
        next_start = (datetime.fromisoformat(ordered_details[index + 1]["start_utc"].replace("Z", "+00:00")).timestamp()
                      if index + 1 < len(ordered_details) else None)
        detail["reflex_overlaps_next_movement"] = next_start is not None and next_start < reflex_end
    summary = summarize(candles_1h, candidates, representatives, internal_hours,
                        internal_events, start, end)
    summary["reference_examples"] = {
        name: {"candidate_detected_exactly": any(row.get("reference_example") == name for row in candidates),
               "selected_as_representative": any(row.get("reference_example") == name for row in representatives)}
        for name in REFERENCE_EXAMPLES
    }
    summary["period_start_utc_iso"] = _iso(start)
    summary["period_end_exclusive_utc_iso"] = _iso(end)
    for row in candidate_rows:
        row["start_utc"] = _iso(row["start"])
        row["end_exclusive_utc"] = _iso(row["end"])
    for row in internal_events:
        row["start_utc"] = _iso(row["start"])
        row["end_exclusive_utc"] = _iso(row["end"])
    for row in internal_hours:
        row["hour_utc"] = _iso(row["hour"])
    output.mkdir(parents=True, exist_ok=False)
    _write_csv(output / "candidatas_1h.csv", candidate_rows)
    _write_csv(output / "movimentos_representativos.csv", event_details)
    _write_csv(output / "candles_15m_destacados.csv", internal_events)
    _write_csv(output / "contagem_interna_por_hora.csv", internal_hours)
    (output / "resumo.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-utc", required=True, help="Ex.: 2026-10-02T07:00:00Z")
    parser.add_argument("--end-utc", required=True, help="Fim exclusivo, ex.: 2026-12-31T07:00:00Z")
    parser.add_argument("--output", required=True, type=Path, help="Pasta nova para os resultados")
    args = parser.parse_args()
    summary = run_research(parse_utc(args.start_utc), parse_utc(args.end_utc), args.output)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
