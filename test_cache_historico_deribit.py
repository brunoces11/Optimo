import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import backtest_store
from cache_historico_deribit import _derive_option_pages, collect_history
from deribit_resolutions import HISTORY_WINDOW_DAYS, REQUESTED_HISTORY_RESOLUTIONS


class HistoricalDeribitCacheTests(unittest.TestCase):
    def test_history_defaults_match_compact_six_month_dataset(self):
        self.assertEqual(HISTORY_WINDOW_DAYS, 183)
        self.assertEqual(REQUESTED_HISTORY_RESOLUTIONS, ('15M', '30M', '1H', '2H', '4H'))
        self.assertEqual(backtest_store.DEFAULT_CACHE_MAX_MB, 1500)

    def test_collect_records_both_markets_and_can_resume_from_cached_pages(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'history.sqlite3'
            option = {'instrument_name': 'BTC-29DEC26-90000-C', 'observed_ms': 1_700_000_000_000,
                      'expiration_ms': 1_700_000_000_000 + 30 * 86_400_000,
                      'strike': 90000.0, 'option_type': 'call',
                      'settlement_currency': 'BTC', 'source': 'test'}
            calls = []

            def pages(market, instrument, resolution, start_ms, end_ms, **kwargs):
                calls.append((market, instrument, resolution, start_ms, end_ms, kwargs))
                return iter([(start_ms, end_ms, {'status': 'ok', 'candles': [], 'version': 'test'})])

            with patch('cache_historico_deribit.backtest_data.option_universe', return_value=[option]), \
                 patch('cache_historico_deribit.backtest_data.iter_candle_pages', side_effect=pages), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = collect_history(path=path, start_ms=1_700_000_000_000,
                    end_ms=1_700_000_000_000 + 14 * 86_400_000,
                    resolutions=('15M', '1H'), markets=('perpetual', 'options'),
                    currencies=('BTC',), max_cache_mb=64)

            self.assertEqual(result['instruments'], 2)
            self.assertEqual(result['pages_ok'], 3)
            self.assertEqual(result['pages_empty'], 1)
            self.assertFalse(result['complete'] is False)
            self.assertEqual({call[0] for call in calls}, {'perpetual', 'options'})
            self.assertEqual(sum(call[2] == '15M' for call in calls), 2)
            self.assertTrue(all(call[5]['max_cache_bytes'] == 64 * 1024 * 1024 for call in calls))
            with backtest_store.connect(path) as db:
                instruments = db.execute('SELECT market,instrument_name FROM market_history_instruments').fetchall()
                run = db.execute('SELECT pages_ok,pages_failed FROM market_history_runs').fetchone()
            self.assertEqual(len(instruments), 2)
            self.assertEqual((run['pages_ok'], run['pages_failed']), (3, 0))

    def test_option_resolutions_derive_standard_ohlcv_from_sparse_fifteen_minute_bars(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'history.sqlite3'
            backtest_store.initialize(path)
            start = 1_700_000_000_000
            start = start - start % (4 * 3_600_000)
            base = [{'time': (start // 1000) + index * 900, 'open': 10 + index,
                     'high': 12 + index, 'low': 9 + index, 'close': 11 + index,
                     'volume': index + 1} for index in range(4)]
            pages = _derive_option_pages(instrument='BTC-29DEC26-90000-C', resolution='1H',
                start_ms=start, end_ms=start + 3_600_000, source_candles=base,
                path=path, max_cache_bytes=0)
            self.assertEqual(len(pages), 1)
            self.assertEqual(pages[0][2]['candles'], [{'time': start // 1000, 'open': 10,
                'high': 15, 'low': 9, 'close': 14, 'volume': 10}])

    def test_partial_option_catalog_is_reported_as_incomplete(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'history.sqlite3'
            option = {'instrument_name': 'BTC-29DEC26-90000-C', 'observed_ms': 1_700_000_000_000,
                      'expiration_ms': 1_700_000_000_000 + 30 * 86_400_000,
                      'strike': 90000.0, 'option_type': 'call', 'settlement_currency': 'BTC',
                      'catalog_incomplete': True, 'source': 'local fallback'}
            with patch('cache_historico_deribit.backtest_data.option_universe', return_value=[option]), \
                 patch('cache_historico_deribit.backtest_data.iter_candle_pages', return_value=iter([])), \
                 contextlib.redirect_stdout(io.StringIO()):
                result = collect_history(path=path, start_ms=1_700_000_000_000,
                    end_ms=1_700_000_000_000 + 14 * 86_400_000,
                    resolutions=('15M',), markets=('options',), currencies=('BTC',))
            self.assertTrue(result['catalog_incomplete'])
            self.assertFalse(result['complete'])


if __name__ == '__main__':
    unittest.main()
