"""SQLite isolado para jobs, checkpoints, resultados e páginas de dados."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Any, Iterator


ROOT = Path(__file__).resolve().parent
DEFAULT_DATABASE = ROOT / 'dados_backtest' / 'backtest.sqlite3'
STATES = {'queued', 'checking', 'running', 'paused', 'completed', 'cancelled', 'failed'}


def database_path() -> Path:
    configured = os.environ.get('OPTIMO_BACKTEST_DATABASE')
    return Path(configured).expanduser() if configured else DEFAULT_DATABASE


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


@contextmanager
def connect(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    target = Path(path) if path is not None else database_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(target, timeout=30, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA busy_timeout=30000')
    db.execute('PRAGMA synchronous=FULL')
    db.execute('PRAGMA journal_mode=WAL')
    try:
        yield db
    finally:
        db.close()


def initialize(path: str | Path | None = None) -> None:
    with connect(path) as db:
        # On a fresh database this lets cache eviction return pages to the file.
        db.execute('PRAGMA auto_vacuum=INCREMENTAL')
        db.executescript('''
            CREATE TABLE IF NOT EXISTS backtest_runs (
                id TEXT PRIMARY KEY,
                idempotency_key TEXT UNIQUE,
                name TEXT NOT NULL,
                config_json TEXT NOT NULL,
                config_hash TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','checking','running','paused','completed','cancelled','failed')),
                control TEXT NOT NULL DEFAULT '',
                progress REAL NOT NULL DEFAULT 0 CHECK(progress >= 0 AND progress <= 1),
                cursor_ms INTEGER,
                checkpoint_json TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                worker_generation INTEGER,
                created_ms INTEGER NOT NULL,
                updated_ms INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS backtest_runs_queue ON backtest_runs(status, created_ms);
            CREATE TABLE IF NOT EXISTS backtest_worker_lease (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), owner TEXT NOT NULL,
                generation INTEGER NOT NULL, expires_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS backtest_data_pages (
                market TEXT NOT NULL, instrument TEXT NOT NULL, resolution TEXT NOT NULL,
                start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
                source TEXT NOT NULL, status TEXT NOT NULL, version TEXT NOT NULL,
                payload_json TEXT NOT NULL, content_hash TEXT NOT NULL,
                fetched_ms INTEGER NOT NULL,
                PRIMARY KEY(market, instrument, resolution, start_ms, end_ms)
            );
            CREATE TABLE IF NOT EXISTS backtest_points (
                run_id TEXT NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
                seq INTEGER NOT NULL, time_ms INTEGER NOT NULL,
                equity_btc REAL, equity_quote REAL, spot REAL,
                detail_json TEXT NOT NULL, content_hash TEXT NOT NULL,
                PRIMARY KEY(run_id, seq)
            );
            CREATE INDEX IF NOT EXISTS backtest_points_time ON backtest_points(run_id, time_ms);
            CREATE TABLE IF NOT EXISTS backtest_trades (
                run_id TEXT NOT NULL REFERENCES backtest_runs(id) ON DELETE CASCADE,
                trade_id TEXT NOT NULL, entry_ms INTEGER NOT NULL, exit_ms INTEGER,
                status TEXT NOT NULL, data_json TEXT NOT NULL, content_hash TEXT NOT NULL,
                PRIMARY KEY(run_id, trade_id)
            );
            CREATE INDEX IF NOT EXISTS backtest_trades_entry ON backtest_trades(run_id, entry_ms);
        ''')


def _decode_run(row: sqlite3.Row) -> dict[str, Any]:
    result = dict(row)
    result['config'] = json.loads(result.pop('config_json'))
    result['checkpoint'] = json.loads(result.pop('checkpoint_json'))
    result['result'] = json.loads(result.pop('result_json')) if result.get('result_json') else None
    result.pop('result_json', None)
    return result


def create_run(name: str, config: dict[str, Any], *, idempotency_key: str | None = None,
               path: str | Path | None = None) -> dict[str, Any]:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        raise ValueError('Nome do backtest inválido.')
    config_json = _canonical(config)
    config_hash = hashlib.sha256(config_json.encode()).hexdigest()
    run_id, now = str(uuid.uuid4()), _now_ms()
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        if idempotency_key:
            existing = db.execute('SELECT * FROM backtest_runs WHERE idempotency_key=?', (idempotency_key,)).fetchone()
            if existing:
                if existing['config_hash'] != config_hash or existing['name'] != name.strip():
                    db.rollback()
                    raise ValueError('Chave de idempotência já usada com outros parâmetros.')
                db.commit()
                return _decode_run(existing)
        db.execute('''INSERT INTO backtest_runs
            (id,idempotency_key,name,config_json,config_hash,status,checkpoint_json,created_ms,updated_ms)
            VALUES (?,?,?,?,?,'queued','{}',?,?)''',
            (run_id, idempotency_key, name.strip(), config_json, config_hash, now, now))
        row = db.execute('SELECT * FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        db.commit()
        return _decode_run(row)


def get_run(run_id: str, path: str | Path | None = None) -> dict[str, Any] | None:
    with connect(path) as db:
        row = db.execute('SELECT * FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        return _decode_run(row) if row else None


def list_runs(path: str | Path | None = None) -> list[dict[str, Any]]:
    with connect(path) as db:
        return [_decode_run(row) for row in db.execute('SELECT * FROM backtest_runs ORDER BY created_ms DESC')]


class ActiveBacktestError(ValueError):
    """An active run cannot be deleted while the worker may still update it."""


def delete_run(run_id: str, path: str | Path | None = None) -> bool:
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT status FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        if row is None:
            db.rollback()
            return False
        if row['status'] in {'queued', 'checking', 'running', 'paused'}:
            db.rollback()
            raise ActiveBacktestError('Cancele o backtest e aguarde o status final antes de excluí-lo.')
        db.execute('DELETE FROM backtest_points WHERE run_id=?', (run_id,))
        db.execute('DELETE FROM backtest_trades WHERE run_id=?', (run_id,))
        db.execute('DELETE FROM backtest_runs WHERE id=?', (run_id,))
        db.commit()
        return True


def request_control(run_id: str, action: str, path: str | Path | None = None) -> dict[str, Any] | None:
    if action not in {'pause', 'resume', 'cancel'}:
        raise ValueError('Ação de controle inválida.')
    now = _now_ms()
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        if row is None:
            db.rollback()
            return None
        status = row['status']
        if action == 'pause' and status in {'queued', 'checking', 'running'}:
            status, control = ('paused', '') if status == 'queued' else (status, 'pause')
        elif action == 'resume' and status in {'paused', 'failed'}:
            status, control = 'queued', ''
            db.execute('UPDATE backtest_runs SET error=NULL,result_json=NULL WHERE id=?', (run_id,))
        elif action == 'cancel' and status in {'queued', 'checking', 'running', 'paused'}:
            status, control = ('cancelled', '') if status in {'queued', 'paused'} else (status, 'cancel')
        else:
            control = row['control']
        db.execute('UPDATE backtest_runs SET status=?,control=?,updated_ms=? WHERE id=?',
                   (status, control, now, run_id))
        updated = db.execute('SELECT * FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        db.commit()
        return _decode_run(updated)


def acquire_lease(owner: str, ttl_ms: int = 60_000, path: str | Path | None = None) -> int | None:
    now = _now_ms()
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT * FROM backtest_worker_lease WHERE singleton=1').fetchone()
        if row and row['owner'] != owner and row['expires_ms'] > now:
            db.rollback()
            return None
        generation = (row['generation'] + (row['owner'] != owner or row['expires_ms'] <= now)) if row else 1
        db.execute('''INSERT INTO backtest_worker_lease(singleton,owner,generation,expires_ms)
            VALUES(1,?,?,?) ON CONFLICT(singleton) DO UPDATE SET owner=excluded.owner,
            generation=excluded.generation,expires_ms=excluded.expires_ms''',
            (owner, generation, now + ttl_ms))
        db.commit()
        return int(generation)


def heartbeat_lease(owner: str, generation: int, ttl_ms: int = 60_000,
                    path: str | Path | None = None) -> bool:
    with connect(path) as db:
        cursor = db.execute('''UPDATE backtest_worker_lease SET expires_ms=?
            WHERE singleton=1 AND owner=? AND generation=?''', (_now_ms() + ttl_ms, owner, generation))
        return cursor.rowcount == 1


def release_lease(owner: str, generation: int, path: str | Path | None = None) -> None:
    with connect(path) as db:
        db.execute('DELETE FROM backtest_worker_lease WHERE singleton=1 AND owner=? AND generation=?',
                   (owner, generation))


def recover_runs(generation: int, path: str | Path | None = None) -> None:
    """Chamado somente após adquirir o lease exclusivo de worker."""
    now = _now_ms()
    with connect(path) as db:
        db.execute('''UPDATE backtest_runs SET status='queued',worker_generation=NULL,updated_ms=?
            WHERE status IN ('checking','running') AND (worker_generation IS NULL OR worker_generation<>?)''',
            (now, generation))


def claim_next(owner: str, generation: int, path: str | Path | None = None) -> dict[str, Any] | None:
    now = _now_ms()
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        lease = db.execute('SELECT owner,generation,expires_ms FROM backtest_worker_lease WHERE singleton=1').fetchone()
        if not lease or lease['owner'] != owner or lease['generation'] != generation or lease['expires_ms'] <= now:
            db.rollback()
            return None
        row = db.execute("SELECT * FROM backtest_runs WHERE status='queued' ORDER BY created_ms LIMIT 1").fetchone()
        if not row:
            db.commit()
            return None
        db.execute("UPDATE backtest_runs SET status='running',worker_generation=?,updated_ms=? WHERE id=? AND status='queued'",
                   (generation, now, row['id']))
        claimed = db.execute('SELECT * FROM backtest_runs WHERE id=?', (row['id'],)).fetchone()
        db.commit()
        return _decode_run(claimed)


def save_page(*, market: str, instrument: str, resolution: str, start_ms: int,
              end_ms: int, source: str, status: str, version: str,
              candles: list[dict[str, Any]], path: str | Path | None = None) -> list[dict[str, Any]]:
    if status not in {'ok', 'unavailable'} or end_ms <= start_ms:
        raise ValueError('Página histórica inválida.')
    payload = {'status': status, 'candles': candles}
    encoded = _canonical(payload)
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        old = db.execute('''SELECT payload_json,content_hash,status FROM backtest_data_pages
            WHERE market=? AND instrument=? AND resolution=? AND start_ms=? AND end_ms=?''',
            (market, instrument, resolution, start_ms, end_ms)).fetchone()
        if old and market == 'delivery' and old['status'] == 'unavailable' and status == 'ok':
            db.execute('''UPDATE backtest_data_pages SET source=?,status=?,version=?,payload_json=?,
                content_hash=?,fetched_ms=? WHERE market=? AND instrument=? AND resolution=? AND start_ms=? AND end_ms=?''',
                (source, status, version, encoded, digest, _now_ms(), market, instrument, resolution, start_ms, end_ms))
        elif old and old['content_hash'] != digest:
            db.rollback()
            raise ValueError('A Deribit retornou conteúdo divergente para a mesma página histórica.')
        elif not old:
            db.execute('''INSERT INTO backtest_data_pages
                (market,instrument,resolution,start_ms,end_ms,source,status,version,payload_json,content_hash,fetched_ms)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                (market, instrument, resolution, start_ms, end_ms, source, status, version, encoded, digest, _now_ms()))
            # Cache persistente e compartilhado entre runs, com limite lógico de disco.
            try:
                max_bytes = max(1, int(os.environ.get('OPTIMO_BACKTEST_CACHE_MAX_MB', '256'))) * 1024 * 1024
            except ValueError:
                max_bytes = 256 * 1024 * 1024
            total = db.execute('SELECT COALESCE(SUM(length(payload_json)),0) AS size FROM backtest_data_pages').fetchone()['size']
            while total > max_bytes:
                oldest = db.execute('''SELECT market,instrument,resolution,start_ms,end_ms,length(payload_json) AS size
                    FROM backtest_data_pages ORDER BY fetched_ms LIMIT 1''').fetchone()
                if not oldest:
                    break
                db.execute('''DELETE FROM backtest_data_pages WHERE market=? AND instrument=?
                    AND resolution=? AND start_ms=? AND end_ms=?''',
                    (oldest['market'], oldest['instrument'], oldest['resolution'], oldest['start_ms'], oldest['end_ms']))
                total -= oldest['size']
        db.commit()
        db.execute('PRAGMA incremental_vacuum(256)')
    return candles


def read_page(*, market: str, instrument: str, resolution: str,
              start_ms: int, end_ms: int, path: str | Path | None = None) -> dict[str, Any] | None:
    with connect(path) as db:
        row = db.execute('''SELECT payload_json,source,version,content_hash FROM backtest_data_pages
            WHERE market=? AND instrument=? AND resolution=? AND start_ms=? AND end_ms=?''',
            (market, instrument, resolution, start_ms, end_ms)).fetchone()
        if not row:
            return None
        result = json.loads(row['payload_json'])
        if hashlib.sha256(_canonical(result).encode()).hexdigest() != row['content_hash']:
            raise ValueError('Página histórica persistida corrompida.')
        db.execute('''UPDATE backtest_data_pages SET fetched_ms=? WHERE market=? AND instrument=?
            AND resolution=? AND start_ms=? AND end_ms=?''',
            (_now_ms(), market, instrument, resolution, start_ms, end_ms))
        result.update(source=row['source'], version=row['version'])
        return result


def save_checkpoint(run_id: str, owner: str, generation: int, *, status: str,
                    progress: float, cursor_ms: int | None, checkpoint: dict[str, Any],
                    points: list[dict[str, Any]], trades: list[dict[str, Any]],
                    result: dict[str, Any] | None = None, error: str | None = None,
                    path: str | Path | None = None) -> None:
    if status not in STATES or not 0 <= progress <= 1:
        raise ValueError('Estado de checkpoint inválido.')
    now = _now_ms()
    checkpoint_json = _canonical(checkpoint)
    result_json = _canonical(result) if result is not None else None
    with connect(path) as db:
        db.execute('BEGIN IMMEDIATE')
        lease = db.execute('SELECT owner,generation,expires_ms FROM backtest_worker_lease WHERE singleton=1').fetchone()
        run = db.execute('SELECT status,worker_generation FROM backtest_runs WHERE id=?', (run_id,)).fetchone()
        if (not lease or lease['owner'] != owner or lease['generation'] != generation or lease['expires_ms'] <= now
                or not run or run['worker_generation'] != generation):
            db.rollback()
            raise RuntimeError('Lease de worker perdido; checkpoint recusado pela proteção de fencing.')
        for point in points:
            encoded = _canonical(point)
            digest = hashlib.sha256(encoded.encode()).hexdigest()
            old = db.execute('SELECT content_hash FROM backtest_points WHERE run_id=? AND seq=?',
                             (run_id, point['seq'])).fetchone()
            if old and old['content_hash'] != digest:
                db.rollback()
                raise ValueError('Replay produziu ponto diferente para a mesma sequência.')
            db.execute('''INSERT OR IGNORE INTO backtest_points
                (run_id,seq,time_ms,equity_btc,equity_quote,spot,detail_json,content_hash)
                VALUES(?,?,?,?,?,?,?,?)''', (run_id, point['seq'], point['time_ms'], point.get('equity_btc'),
                    point.get('equity_quote'), point.get('spot'), encoded, digest))
        latest_trades = {trade['trade_id']: trade for trade in trades}
        for trade in latest_trades.values():
            encoded = _canonical(trade)
            digest = hashlib.sha256(encoded.encode()).hexdigest()
            old = db.execute('SELECT content_hash,data_json FROM backtest_trades WHERE run_id=? AND trade_id=?',
                             (run_id, trade['trade_id'])).fetchone()
            if old and old['content_hash'] != digest:
                old_data = json.loads(old['data_json'])
                can_close = (old_data.get('status') == 'open' and trade.get('status') in {'closed', 'settled'}
                             and old_data.get('entry_ms') == trade.get('entry_ms')
                             and old_data.get('market') == trade.get('market'))
                if not can_close:
                    db.rollback()
                    raise ValueError('Replay produziu operação divergente para o mesmo identificador.')
                db.execute('''UPDATE backtest_trades SET exit_ms=?,status=?,data_json=?,content_hash=?
                    WHERE run_id=? AND trade_id=?''',
                    (trade.get('exit_ms'), trade['status'], encoded, digest, run_id, trade['trade_id']))
            else:
                db.execute('''INSERT OR IGNORE INTO backtest_trades
                    (run_id,trade_id,entry_ms,exit_ms,status,data_json,content_hash)
                    VALUES(?,?,?,?,?,?,?)''', (run_id, trade['trade_id'], trade['entry_ms'], trade.get('exit_ms'),
                        trade['status'], encoded, digest))
        db.execute('''UPDATE backtest_runs SET status=?,progress=?,cursor_ms=?,checkpoint_json=?,
            result_json=?,error=?,updated_ms=? WHERE id=?''',
            (status, progress, cursor_ms, checkpoint_json, result_json, error, now, run_id))
        db.commit()


def results(run_id: str, path: str | Path | None = None) -> dict[str, Any] | None:
    with connect(path) as db:
        if db.execute('SELECT 1 FROM backtest_runs WHERE id=?', (run_id,)).fetchone() is None:
            return None
        points = [json.loads(row['detail_json']) for row in db.execute(
            'SELECT detail_json FROM backtest_points WHERE run_id=? ORDER BY seq', (run_id,))]
        trades = [json.loads(row['data_json']) for row in db.execute(
            'SELECT data_json FROM backtest_trades WHERE run_id=? ORDER BY entry_ms,trade_id', (run_id,))]
        return {'points': points, 'trades': trades}


def results_page(run_id: str, *, points_after: int = -1, point_limit: int = 1000,
                 trade_offset: int = 0, trade_limit: int = 100,
                 path: str | Path | None = None) -> dict[str, Any] | None:
    if points_after < -1 or not 1 <= point_limit <= 2000 or trade_offset < 0 or not 1 <= trade_limit <= 500:
        raise ValueError('Paginação de resultados inválida.')
    with connect(path) as db:
        if db.execute('SELECT 1 FROM backtest_runs WHERE id=?', (run_id,)).fetchone() is None:
            return None
        point_rows = db.execute('''SELECT seq,detail_json FROM backtest_points
            WHERE run_id=? AND seq>? ORDER BY seq LIMIT ?''', (run_id, points_after, point_limit + 1)).fetchall()
        has_more_points = len(point_rows) > point_limit
        point_rows = point_rows[:point_limit]
        trade_rows = db.execute('''SELECT data_json FROM backtest_trades WHERE run_id=?
            ORDER BY entry_ms,trade_id LIMIT ? OFFSET ?''', (run_id, trade_limit + 1, trade_offset)).fetchall()
        has_more_trades = len(trade_rows) > trade_limit
        trade_rows = trade_rows[:trade_limit]
        last_point = db.execute('SELECT MAX(seq) AS seq FROM backtest_points WHERE run_id=?', (run_id,)).fetchone()['seq']
        return {'points': [json.loads(row['detail_json']) for row in point_rows],
                'trades': [json.loads(row['data_json']) for row in trade_rows],
                'last_seq': last_point,
                'next_points_after': point_rows[-1]['seq'] if has_more_points and point_rows else None,
                'next_trade_offset': trade_offset + trade_limit if has_more_trades else None}


def result_curve(run_id: str, *, point_limit: int = 1500,
                 path: str | Path | None = None) -> dict[str, Any] | None:
    if not 100 <= point_limit <= 5000:
        raise ValueError('Limite da curva inválido.')
    with connect(path) as db:
        if db.execute('SELECT 1 FROM backtest_runs WHERE id=?', (run_id,)).fetchone() is None:
            return None
        total = db.execute('SELECT COUNT(*) AS count FROM backtest_points WHERE run_id=?', (run_id,)).fetchone()['count']
        stride = max(1, (total + point_limit - 1) // point_limit)
        rows = db.execute('''WITH curve AS (
                SELECT seq, detail_json, equity_quote,
                       LAG(equity_quote) OVER (ORDER BY seq) AS previous_equity,
                       LEAD(equity_quote) OVER (ORDER BY seq) AS next_equity
                FROM backtest_points WHERE run_id=?
            )
            SELECT detail_json FROM curve
            WHERE seq % ? = 0 OR seq=(SELECT MAX(seq) FROM curve)
               OR (equity_quote IS NULL AND (previous_equity IS NOT NULL OR next_equity IS NOT NULL))
            ORDER BY seq''', (run_id, stride)).fetchall()
        return {'points': [json.loads(row['detail_json']) for row in rows],
                'point_count': total, 'stride': stride}
