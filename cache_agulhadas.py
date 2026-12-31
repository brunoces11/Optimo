"""Cache incremental local de candles Deribit BTC-PERPETUAL para pesquisa."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any, Callable

from tempo_real import pagina_atual


HOUR = 3_600
QUARTER_HOUR = 900
INITIAL_DAYS = 90
RESOLUTIONS = {"15M": QUARTER_HOUR, "1H": HOUR}
DEFAULT_DB = Path(__file__).resolve().parent / "dados_backtest" / "agulhadas.sqlite3"


def _connect(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(db_path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS candles (
        resolution TEXT NOT NULL CHECK(resolution IN ('15M', '1H')),
        time INTEGER NOT NULL,
        open REAL NOT NULL,
        high REAL NOT NULL,
        low REAL NOT NULL,
        close REAL NOT NULL,
        volume REAL NOT NULL,
        source TEXT NOT NULL,
        instrument TEXT NOT NULL,
        PRIMARY KEY (resolution, time)
    )""")
    return db


def _validate(rows: list[dict[str, Any]], resolution: str,
              expected_start: int, expected_end: int) -> None:
    step = RESOLUTIONS[resolution]
    expected_times = list(range(expected_start, expected_end, step))
    if [row.get("time") for row in rows] != expected_times:
        raise ValueError(f"Cobertura incompleta, desordenada ou duplicada em {resolution}.")
    for row in rows:
        values = [row.get(field) for field in ("open", "high", "low", "close", "volume")]
        if any(type(value) not in (int, float) for value in values):
            raise ValueError(f"OHLCV ausente ou inválido em {resolution}, {row['time']}.")
        opening, high, low, close, volume = values
        if (any(value <= 0 for value in (opening, high, low, close))
                or not low <= min(opening, close) <= max(opening, close) <= high
                or volume < 0):
            raise ValueError(f"OHLCV inconsistente em {resolution}, {row['time']}.")


def _fetch_interval(resolution: str, start: int, end: int,
                    fetch_page: Callable[..., dict[str, Any]]) -> list[dict[str, Any]]:
    """Baixa [start,end) em páginas e devolve somente candles fechados."""
    version: str | None = None
    before: int | None = end
    pages: list[list[dict[str, Any]]] = []
    oldest: int | None = None
    while before is not None and (oldest is None or oldest > start):
        page = fetch_page(resolution, limit=1_900, before=before, version=version)
        version = page["version"]
        bars = page["candles"]
        if not bars:
            raise ValueError(f"Deribit não retornou dados de {resolution} antes de {before}.")
        pages.append(bars)
        oldest = bars[0]["time"]
        next_before = page.get("next_before")
        if next_before is None or next_before >= before:
            break
        before = next_before
    by_time = {bar["time"]: bar for page in pages for bar in page}
    rows = [by_time[timestamp] for timestamp in sorted(by_time) if start <= timestamp < end]
    _validate(rows, resolution, start, end)
    return rows


def atualizar_cache(path: str | Path = DEFAULT_DB, *, now: int | None = None,
                    fetch_page: Callable[..., dict[str, Any]] = pagina_atual) -> dict[str, Any]:
    """Cria os primeiros 30 dias e, nas execuções seguintes, acrescenta candles fechados."""
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    if type(now) is not int or now < 0:
        raise ValueError("now precisa ser um timestamp UTC inteiro não negativo.")

    db = _connect(path)
    summary: dict[str, Any] = {"instrument": "BTC-PERPETUAL", "source": "Deribit", "database": str(Path(path))}
    try:
        pending: dict[str, list[dict[str, Any]]] = {}
        for resolution, step in RESOLUTIONS.items():
            # O limite exclusivo é o início da vela atual: ela ainda não está fechada.
            end = now // step * step
            existing = db.execute(
                "SELECT time FROM candles WHERE resolution=? ORDER BY time", (resolution,)
            ).fetchall()
            target_start = end - INITIAL_DAYS * 24 * HOUR
            if existing:
                times = [row["time"] for row in existing]
                if any(right - left != step for left, right in zip(times, times[1:])):
                    raise ValueError(f"Cache local contém lacunas ou duplicatas em {resolution}.")
                intervals = []
                if times[0] > target_start:
                    intervals.append((target_start, times[0]))
                tail_start = max(times[-1] - step, times[0])
                if tail_start < end:
                    intervals.append((tail_start, end))
            else:
                intervals = [(target_start, end)]
            bars_by_time: dict[int, dict[str, Any]] = {}
            for start, interval_end in intervals:
                if start % step or interval_end % step or interval_end <= start:
                    raise ValueError(f"Limites do cache desalinhados em {resolution}.")
                fetched = _fetch_interval(resolution, start, interval_end, fetch_page)
                bars_by_time.update({bar["time"]: bar for bar in fetched})
            pending[resolution] = [bars_by_time[timestamp] for timestamp in sorted(bars_by_time)]

        # Só publicar as duas resoluções depois que ambas foram obtidas e validadas.
        with db:
            for resolution, fresh in pending.items():
                db.executemany(
                    """INSERT INTO candles
                    (resolution,time,open,high,low,close,volume,source,instrument)
                    VALUES (:resolution,:time,:open,:high,:low,:close,:volume,:source,:instrument)
                    ON CONFLICT(resolution,time) DO UPDATE SET
                    open=excluded.open, high=excluded.high, low=excluded.low,
                    close=excluded.close, volume=excluded.volume,
                    source=excluded.source, instrument=excluded.instrument""",
                    [{"resolution": resolution, "time": bar["time"], "open": bar["open"],
                      "high": bar["high"], "low": bar["low"], "close": bar["close"],
                      "volume": bar["volume"], "source": "Deribit", "instrument": "BTC-PERPETUAL"}
                     for bar in fresh],
                )
        for resolution, step in RESOLUTIONS.items():
            fresh = pending[resolution]
            stored = db.execute(
                "SELECT COUNT(*) AS n, MIN(time) AS first, MAX(time) AS last FROM candles WHERE resolution=?",
                (resolution,),
            ).fetchone()
            summary[resolution] = {
                "added_or_refreshed": len(fresh), "cached_candles": stored["n"],
                "first_utc": datetime.fromtimestamp(stored["first"], timezone.utc).isoformat().replace("+00:00", "Z"),
                "last_start_utc": datetime.fromtimestamp(stored["last"], timezone.utc).isoformat().replace("+00:00", "Z"),
                "last_closed_end_utc": datetime.fromtimestamp(stored["last"] + step, timezone.utc).isoformat().replace("+00:00", "Z"),
            }
    finally:
        db.close()
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="SQLite local (padrão: dados_backtest/agulhadas.sqlite3)")
    args = parser.parse_args()
    print(json.dumps(atualizar_cache(args.db), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
