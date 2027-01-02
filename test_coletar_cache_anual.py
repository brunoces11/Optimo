import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import backtest_store
import cache_historico_deribit as collector
from scripts import coletar_cache_anual as annual


class AnnualCacheTests(unittest.TestCase):
    def test_missing_ranges_handles_overlaps_and_unavailable_pages(self):
        self.assertEqual(annual.missing_ranges([(0, 10), (5, 20), (30, 40)], 5, 45),
                         [(20, 30), (40, 45)])
        self.assertEqual(annual.missing_ranges([(0, 50)], 5, 45), [])

    def test_restart_queries_only_missing_partial_page(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / 'cache.sqlite3'
            collector.initialize_history_tables(db)
            end = 1_800_000_000_000
            end = annual.floor_interval(end, '4H')
            start = end - 4 * 3_600_000
            split = start + 2 * 3_600_000
            option = {'instrument_name': 'BTC-TEST-C', 'observed_ms': start,
                      'expiration_ms': end, 'settlement_currency': 'BTC'}

            def save(market, instrument, resolution, first, last):
                backtest_store.save_page(market=market, instrument=instrument,
                    resolution=resolution, start_ms=first, end_ms=last, source='test',
                    status='unavailable', version='test', candles=[], path=db,
                    max_cache_bytes=100_000_000)

            for resolution in annual.REQUESTED_HISTORY_RESOLUTIONS:
                save('options', option['instrument_name'], resolution, start,
                     split if resolution == '15M' else end)
                save('perpetual', collector.PERPETUAL, resolution,
                     end - annual.WINDOW_DAYS * annual.DAY_MS, end)
            requests = []

            def chart(market, instrument, resolution, first, last, **kwargs):
                cached = backtest_store.read_page(market=market, instrument=instrument,
                    resolution=resolution, start_ms=first, end_ms=last, path=db)
                if cached is None:
                    requests.append((first, last))
                    save(market, instrument, resolution, first, last)
                    cached = {'status': 'unavailable', 'candles': []}
                return cached

            def collect(**kwargs):
                annual.backtest_data._chart_page('options', option['instrument_name'],
                    '15M', start, end, db_path=db, use_cache=True, max_cache_bytes=100_000_000)
                collector.print(json.dumps({'instrument': option['instrument_name'],
                    'resolution': '15M', 'status': 'unavailable', 'start_ms': start,
                    'end_ms': end, 'candles': 0}))
                return {'pages_failed': 0, 'pages_empty': 1, 'catalog_incomplete': False, 'errors': []}

            output = io.StringIO()
            with patch.object(sys, 'argv', ['collector', '--db', str(db)]), \
                 patch.object(annual.time, 'time_ns', return_value=end * 1_000_000), \
                 patch.object(annual, 'load_catalog', return_value=([option], False)), \
                 patch.object(annual.backtest_data, '_chart_page', side_effect=chart), \
                 patch.object(collector, 'collect_history', side_effect=collect) as run, \
                 contextlib.redirect_stdout(output):
                self.assertEqual(annual.main(), 0)
                self.assertEqual(annual.main(), 0)
            lines = output.getvalue().splitlines()
            progress = next(index for index, line in enumerate(lines) if line.startswith('Progresso:'))
            self.assertIn('BTC-TEST-C', lines[progress + 1])
            self.assertIn(annual.format_time(start), lines[progress + 1])
            self.assertIn('intervalo 15M; status unavailable; candles 0', lines[progress + 1])
            self.assertEqual(requests, [(split, end)])
            self.assertEqual(run.call_count, 1)


if __name__ == '__main__':
    unittest.main()
