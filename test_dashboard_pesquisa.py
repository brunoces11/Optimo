import csv
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from dashboard_pesquisa import load_dashboard


class DashboardResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.folder = self.root / 'study'
        self.folder.mkdir()
        self.summary = {'instrument': 'BTC-PERPETUAL', 'source': 'Deribit', 'resolution_primary': '1H', 'resolution_internal': '15M', 'period_start_utc_iso': '2026-01-01T00:00:00Z', 'period_end_exclusive_utc_iso': '2026-01-01T02:00:00Z', 'representative_movements': 1, 'hourly_rows': 2, 'total_hours_in_period': 2, 'highlighted_15m_candles': 1, 'hours_with_internal_15m_highlight': 1, 'hourly_window_candidates_before_deduplication': 2, 'z_threshold': 2, 'representatives_by_duration_hours': {str(i): int(i == 1) for i in range(1, 9)}}
        (self.folder / 'resumo.json').write_text(json.dumps(self.summary), encoding='utf-8')
        self.write('movimentos_representativos.csv', [{'start_utc': '2026-01-01T00:00:00Z', 'end_exclusive_utc': '2026-01-01T01:00:00Z', 'duration': '1', 'amplitude_pct': '2.5', 'volume_spike_timestamps': '[{"phase":"before"}]', 'reflex': '{"complete":true}', 'reflex_overlaps_next_movement': 'False'}])
        self.write('contagem_interna_por_hora.csv', [{'hour_utc': '2026-01-01T00:00:00Z', 'highlighted_15m_count': '1', 'complete': 'True'}, {'hour_utc': '2026-01-01T01:00:00Z', 'highlighted_15m_count': '0', 'complete': 'True'}])
        self.write('candles_15m_destacados.csv', [{'start_utc': '2026-01-01T00:00:00Z'}])

    def write(self, name, rows):
        with (self.folder / name).open('w', encoding='utf-8', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=rows[0].keys())
            writer.writeheader()
            writer.writerows(rows)

    def test_aggregates_and_handles_no_intervals(self):
        result = load_dashboard(self.root)
        self.assertEqual(result['count'], 1)
        self.assertEqual(result['amplitude']['median'], 2.5)
        self.assertEqual(result['internal']['candles'], 1)
        self.assertEqual(result['volume_reflex']['before'], 1)
        self.assertIsNone(result['intervals']['median'])

    def test_missing_data_is_not_silently_replaced(self):
        (self.folder / 'candles_15m_destacados.csv').unlink()
        with self.assertRaisesRegex(ValueError, 'incompleta'):
            load_dashboard(self.root)

    def test_inconsistent_summary_is_rejected(self):
        self.summary['highlighted_15m_candles'] = 2
        (self.folder / 'resumo.json').write_text(json.dumps(self.summary), encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'inconsistentes'):
            load_dashboard(self.root)


if __name__ == '__main__':
    unittest.main()
