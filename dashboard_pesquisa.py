"""Read and aggregate one completed agulhadas research result for the dashboard."""
from __future__ import annotations

import csv
from collections import Counter
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics


ROOT = Path(__file__).resolve().parent / 'dados_backtest'
REQUIRED = ('resumo.json', 'movimentos_representativos.csv', 'contagem_interna_por_hora.csv', 'candles_15m_destacados.csv')


def _utc(value: str) -> datetime:
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None or result.utcoffset() != timezone.utc.utcoffset(result):
        raise ValueError('Data sem fuso UTC')
    return result


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding='utf-8-sig', newline='') as file:
        return list(csv.DictReader(file))


def load_dashboard(root: Path = ROOT) -> dict:
    """Choose the most recently completed research interval and validate its files."""
    choices = []
    for summary_path in root.glob('*/resumo.json'):
        try:
            summary = json.loads(summary_path.read_text(encoding='utf-8-sig'))
            if summary.get('instrument') != 'BTC-PERPETUAL' or summary.get('resolution_primary') != '1H' or summary.get('resolution_internal') != '15M':
                continue
            end = _utc(summary['period_end_exclusive_utc_iso'])
            choices.append((end, summary_path.parent.name, summary_path.parent, summary))
        except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
    if not choices:
        raise FileNotFoundError('Nenhuma pesquisa de agulhadas concluída foi encontrada.')
    _, _, folder, summary = max(choices, key=lambda item: (item[0], item[1]))
    if not all((folder / name).is_file() for name in REQUIRED):
        raise ValueError('A pesquisa mais recente está incompleta; verifique os arquivos da execução.')
    start, end = _utc(summary['period_start_utc_iso']), _utc(summary['period_end_exclusive_utc_iso'])
    if start >= end:
        raise ValueError('Período da pesquisa inválido.')
    movements = []
    for row in _rows(folder / 'movimentos_representativos.csv'):
        t, finish = _utc(row['start_utc']), _utc(row['end_exclusive_utc'])
        amplitude, duration = float(row['amplitude_pct']), int(row['duration'])
        if not math.isfinite(amplitude) or amplitude < 0 or not 1 <= duration <= 8 or not start <= t < finish <= end or (finish - t).total_seconds() != duration * 3600:
            raise ValueError('Movimento com dados inválidos.')
        spikes = json.loads(row['volume_spike_timestamps'])
        reflex = json.loads(row['reflex'])
        if not isinstance(spikes, list) or not isinstance(reflex, dict) or row['reflex_overlaps_next_movement'] not in ('True', 'False'):
            raise ValueError('Contexto de volume ou reflexo inválido.')
        movements.append({'start': row['start_utc'], 'end': row['end_exclusive_utc'], 'amplitude': amplitude, 'duration': duration,
                          'volume_before': any(item.get('phase') == 'before' for item in spikes),
                          'reflex_complete': reflex.get('complete') is True, 'reflex_overlap': row['reflex_overlaps_next_movement'] == 'True'})
    movements.sort(key=lambda row: row['start'])
    if len(movements) != summary['representative_movements'] or any(_utc(a['end']) > _utc(b['start']) for a, b in zip(movements, movements[1:])):
        raise ValueError('Representantes inconsistentes com o resumo ou sobrepostos.')
    hours = _rows(folder / 'contagem_interna_por_hora.csv')
    daily: Counter[str] = Counter()
    for i, row in enumerate(hours):
        timestamp, count = _utc(row['hour_utc']), int(row['highlighted_15m_count'])
        if (timestamp - start).total_seconds() != i * 3600 or not 0 <= count <= 4 or row['complete'] != 'True':
            raise ValueError('Contagem horária incompleta ou inválida.')
        daily[timestamp.date().isoformat()] += count
    count15 = sum(daily.values())
    quarters = _rows(folder / 'candles_15m_destacados.csv')
    quarter_times = [_utc(row['start_utc']) for row in quarters]
    if any(not start <= t < end or (t - start).total_seconds() % 900 != 0 for t in quarter_times) or len(set(quarter_times)) != len(quarter_times):
        raise ValueError('Candles internos fora do período ou duplicados.')
    quarter_hours = Counter(t.replace(minute=0, second=0, microsecond=0) for t in quarter_times)
    if len(hours) != summary['hourly_rows'] or len(hours) != summary['total_hours_in_period'] or (end - start).total_seconds() != len(hours) * 3600 or count15 != summary['highlighted_15m_candles'] or sum(int(row['highlighted_15m_count']) > 0 for row in hours) != summary['hours_with_internal_15m_highlight'] or len(quarters) != count15 or any(quarter_hours[_utc(row['hour_utc'])] != int(row['highlighted_15m_count']) for row in hours):
        raise ValueError('Contagens internas inconsistentes com o resumo.')
    intervals = [(_utc(b['start']) - _utc(a['start'])).total_seconds() / 3600 for a, b in zip(movements, movements[1:])]
    durations = Counter(item['duration'] for item in movements)
    if any(durations[i] != int(summary['representatives_by_duration_hours'][str(i)]) for i in range(1, 9)):
        raise ValueError('Durações inconsistentes com o resumo.')
    return {'metadata': {'instrument': summary['instrument'], 'source': summary['source'], 'start': summary['period_start_utc_iso'], 'end': summary['period_end_exclusive_utc_iso'], 'threshold': summary['z_threshold'], 'primary': summary['resolution_primary'], 'internal': summary['resolution_internal']},
            'count': len(movements), 'candidates': summary['hourly_window_candidates_before_deduplication'],
            'amplitude': {'median': statistics.median(m['amplitude'] for m in movements) if movements else None, 'top': sorted(movements, key=lambda item: item['amplitude'], reverse=True)[:10]},
            'duration': [{'hours': i, 'count': durations[i]} for i in range(1, 9)],
            'intervals': {'median': statistics.median(intervals) if intervals else None, 'min': min(intervals) if intervals else None, 'max': max(intervals) if intervals else None, 'count': len(intervals), 'bins': [{'label': label, 'count': sum(lo <= value <= hi for value in intervals)} for label, lo, hi in [('1–3 h', 1, 3), ('4–6 h', 4, 6), ('7–24 h', 7, 24), ('25–72 h', 25, 72), ('>72 h', 73, float('inf'))]]},
            'internal': {'candles': count15, 'hours': summary['hours_with_internal_15m_highlight'], 'daily': [{'date': day, 'count': count} for day, count in sorted(daily.items())]},
            'volume_reflex': {'before': sum(m['volume_before'] for m in movements), 'overlap': sum(m['reflex_overlap'] for m in movements), 'complete': sum(m['reflex_complete'] for m in movements)}}
