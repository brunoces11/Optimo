import tempfile
import io
import json
import unittest
from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import backtest_store
import backtest_data
from backtest_engine import (OPTION_STRUCTURES, RESOLUTIONS, atr, rsi, strategy_signal,
                             validate_candle, volatility_expansion_factors)
from backtest_runner import (BacktestWorker, _close_options, _margin_rate, _metrics,
                             _new_checkpoint, _open_options, _process_page, _select_option_legs)
from backtest_service import catalog, normalize_config
from deribit_resolutions import floor_interval


class BacktestEngineTests(unittest.TestCase):
    def setUp(self):
        self.base = 1_700_000_000 // 900 * 900
        self.bars = [
            {'time': self.base, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 900, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 1800, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 2700, 'open': 9, 'high': 10, 'low': 8, 'close': 8.5, 'volume': 1},
            {'time': self.base + 3600, 'open': 8.4, 'high': 8.8, 'low': 8, 'close': 8.2, 'volume': 1},
        ]
        self.config = normalize_config({
            'asset': 'spot', 'resolution': '15M', 'start_ms': self.base * 1000,
            'end_ms': (self.base + 4500) * 1000, 'strategy_id': 'support_breakout',
            'params': {'window': 3, 'atr_period': 2, 'stop_atr': 2,
                       'reward_risk': 2, 'max_holding_bars': 10},
            'initial_quote': 10000, 'initial_btc': 1, 'position_size_pct': 10,
        })

    def test_strategy_signal_uses_closed_history_only(self):
        signal = strategy_signal('support_breakout', self.bars, 3, self.config['params'], {})
        with_future = strategy_signal('support_breakout', self.bars + [
            {'time': self.base + 4500, 'open': 8, 'high': 9, 'low': 7, 'close': 7.5, 'volume': 4}
        ], 3, self.config['params'], {})
        self.assertEqual(signal.action, 'enter_short')
        self.assertEqual(signal, with_future)

    def test_zero_volume_candle_cannot_fill_spot_order(self):
        bars = [dict(item) for item in self.bars]
        bars[4]['volume'] = 0
        state = _new_checkpoint(self.config)
        points, trades, pending = _process_page({}, self.config, bars, state, [], {}, {})
        self.assertFalse(pending)
        self.assertEqual(state['counts']['fills'], 0)
        self.assertEqual(state['counts']['unfilled_zero_volume'], 1)
        self.assertIsNone(state['position'])
        self.assertEqual(len(points), 5)
        self.assertEqual(trades, [])

    def test_entry_is_scheduled_after_signal_and_fills_next_candle(self):
        state = _new_checkpoint(self.config)
        points, trades, pending = _process_page({}, self.config, self.bars[:4], state, [], {}, {})
        self.assertFalse(pending)
        self.assertEqual(state['counts']['fills'], 0)
        self.assertEqual(state['pending']['action'], 'enter_short')
        self.assertEqual(trades, [])
        self.assertEqual(len(points), 4)

    def test_processing_in_chunks_preserves_the_same_strategy_state(self):
        whole_state = _new_checkpoint(self.config)
        whole_points, whole_trades, _ = _process_page({}, self.config, self.bars, whole_state, [], {}, {})
        chunk_state = _new_checkpoint(self.config)
        first_points, first_trades, _ = _process_page({}, self.config, self.bars[:4], chunk_state, [], {}, {})
        second_points, second_trades, _ = _process_page({}, self.config, self.bars[4:], chunk_state, [], {}, {})
        self.assertEqual(first_points + second_points, whole_points)
        self.assertEqual(first_trades + second_trades, whole_trades)
        self.assertEqual(chunk_state, whole_state)

    def test_net_pnl_includes_open_position_mark_and_separates_realized(self):
        state = _new_checkpoint(self.config)
        state['initial_equity_quote'] = '100'
        points = [{'equity_quote': 100}, {'equity_quote': 120}]
        trades = [{'status': 'closed', 'pnl_quote': '15'}]
        result = _metrics(state, self.config, points, trades)
        self.assertEqual(result['net_pnl_quote'], 20)
        self.assertEqual(result['realized_pnl_quote'], 15)

    def test_realized_pnl_remains_available_when_option_marks_are_missing(self):
        state = _new_checkpoint(self.config)
        state['initial_equity_quote'] = '100'
        state['metrics_valid'] = False
        result = _metrics(state, self.config, [{'equity_quote': None}],
                          [{'status': 'closed', 'pnl_quote': '15'}])
        self.assertFalse(result['metrics_available'])
        self.assertTrue(result['realized_pnl_available'])
        self.assertEqual(result['realized_pnl_quote'], 15)

    def test_missing_final_mark_is_not_replaced_by_an_earlier_equity(self):
        state = _new_checkpoint(self.config)
        state['initial_equity_quote'] = '100'
        result = _metrics(state, self.config, [{'equity_quote': 120}, {'equity_quote': None}], [])
        self.assertIsNone(result['total_return_pct'])
        self.assertIsNone(result['net_pnl_quote'])
        self.assertFalse(result['return_available'])

    def test_known_endpoints_allow_return_but_not_drawdown_through_mark_gaps(self):
        state = _new_checkpoint(self.config)
        state['initial_equity_quote'] = '100'
        state['metrics_valid'] = False
        state['warnings'] = ['mark_stale_or_missing']
        result = _metrics(state, self.config,
                          [{'equity_quote': 100}, {'equity_quote': None}, {'equity_quote': 120}], [])
        self.assertAlmostEqual(result['total_return_pct'], 20)
        self.assertEqual(result['net_pnl_quote'], 20)
        self.assertTrue(result['return_available'])
        self.assertIsNone(result['max_drawdown_pct'])
        self.assertFalse(result['drawdown_available'])

    def test_unknown_execution_data_still_prevents_a_conclusive_return(self):
        state = _new_checkpoint(self.config)
        state['initial_equity_quote'] = '100'
        state['metrics_valid'] = False
        for warning in ('option_entry_trade_data_unavailable_or_missing',
                        'option_exit_trade_data_unavailable_or_missing'):
            with self.subTest(warning=warning):
                state['warnings'] = [warning]
                result = _metrics(state, self.config, [{'equity_quote': 120}], [])
                self.assertIsNone(result['total_return_pct'])
                self.assertFalse(result['return_available'])

    def test_missing_candle_volume_is_not_assumed_tradable(self):
        with self.assertRaisesRegex(ValueError, 'volume'):
            validate_candle({'time': self.base, 'open': 1, 'high': 1, 'low': 1, 'close': 1})

    def test_wilder_indicators_and_margin_formulas(self):
        candles = [{'time': i, 'open': x, 'high': x + 1, 'low': x - 1,
                    'close': x, 'volume': 1} for i, x in enumerate([10, 11, 10, 12, 11])]
        self.assertIsNotNone(atr(candles, 4, 2))
        self.assertGreater(rsi([10, 11, 12, 11, 10], 4, 2), 0)
        self.assertAlmostEqual(float(_margin_rate('put', 100000, 100000, 0.1, 'BTC')), 0.25)
        self.assertAlmostEqual(float(_margin_rate('call', 100000, 100000, 1000, 'USDC')), 16000)

    def test_catalog_exposes_signals_structures_and_compact_history_intervals(self):
        result = catalog()
        self.assertEqual(len(result['strategies']), 7)
        self.assertEqual(len(result['option_structures']), 8)
        self.assertIn('volatility_expansion', {item['id'] for item in result['strategies']})
        self.assertEqual([item['id'] for item in result['resolutions']],
                         ['15M', '30M', '1H', '2H', '4H'])

    def test_backtest_window_is_limited_to_six_months(self):
        start = floor_interval(1_700_000_000_000, '15M')
        with self.assertRaisesRegex(ValueError, 'seis meses'):
            normalize_config({'asset': 'spot', 'resolution': '15M',
                'start_ms': start, 'end_ms': start + 184 * 86_400_000,
                'strategy_id': 'support_breakout', 'params': {'window': 3}})

    def test_volatility_expansion_multiplies_vol_range_and_volume_factors(self):
        bars = []
        close = 100.0
        jumps = (1.03, 0.96, 1.04, 0.95)
        for index in range(53):
            if index < 49:
                close *= 1.0005 if index % 2 else 0.9995
                volume = 1.0
                width = 0.001
            else:
                close *= jumps[index - 49]
                volume = 5.0
                width = 0.01
            bars.append({'time': 1_700_000_000 + index * 900, 'open': close,
                         'high': close * (1 + width), 'low': close * (1 - width),
                         'close': close, 'volume': volume})
        factors = volatility_expansion_factors(bars, 52, {
            'short_window': 4, 'baseline_window': 48, 'expansion_multiple': 1.5,
            'range_multiple': 1.25, 'volume_multiple': 1.2,
            'score_threshold': 0.65, 'exit_score_threshold': 0.35,
            'max_holding_bars': 24,
        })
        signal = strategy_signal('volatility_expansion', bars, 52, {}, {})
        self.assertIsNotNone(factors)
        self.assertGreater(factors['volatility_ratio'], 1.5)
        self.assertGreater(factors['range_ratio'], 1.25)
        self.assertGreater(factors['volume_ratio'], 1.2)
        self.assertEqual(signal.action, 'enter_long_vol')
        self.assertGreaterEqual(signal.factor_score, 1.0)
        self.assertGreater(factors['volatility_factor'], 1.0)
        self.assertGreater(factors['range_factor'], 1.0)
        self.assertGreater(factors['volume_factor'], 1.0)

    def test_volatility_expansion_does_not_enter_without_volume_confirmation(self):
        bars = []
        close = 100.0
        jumps = (1.03, 0.96, 1.04, 0.95)
        for index in range(53):
            if index < 49:
                close *= 1.0005 if index % 2 else 0.9995
                width = 0.001
            else:
                close *= jumps[index - 49]
                width = 0.01
            bars.append({'time': 1_700_000_000 + index * 900, 'open': close,
                         'high': close * (1 + width), 'low': close * (1 - width),
                         'close': close, 'volume': 1.0})
        signal = strategy_signal('volatility_expansion', bars, 52, {}, {})
        self.assertIsNone(signal.action)


class BacktestStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'backtest.sqlite3'
        backtest_store.initialize(self.path)

    def test_checkpoint_replay_is_idempotent_and_trade_can_close_once(self):
        run = backtest_store.create_run('test', {'x': 1}, idempotency_key='same', path=self.path)
        again = backtest_store.create_run('test', {'x': 1}, idempotency_key='same', path=self.path)
        self.assertEqual(run['id'], again['id'])
        generation = backtest_store.acquire_lease('worker', path=self.path)
        claimed = backtest_store.claim_next('worker', generation, path=self.path)
        point = {'seq': 0, 'time_ms': 1000, 'spot': 100, 'equity_quote': 1000,
                 'equity_btc': 10, 'detail': {'risk_status': 'ok'}}
        trade = {'trade_id': 't1', 'entry_ms': 1000, 'exit_ms': None, 'status': 'open', 'market': 'spot'}
        backtest_store.save_checkpoint(run['id'], 'worker', generation, status='running',
            progress=0.5, cursor_ms=1000, checkpoint={'seq': 1}, points=[point], trades=[trade], path=self.path)
        backtest_store.save_checkpoint(run['id'], 'worker', generation, status='running',
            progress=0.5, cursor_ms=1000, checkpoint={'seq': 1}, points=[point], trades=[trade], path=self.path)
        closed = {**trade, 'exit_ms': 2000, 'status': 'closed'}
        backtest_store.save_checkpoint(run['id'], 'worker', generation, status='completed',
            progress=1, cursor_ms=2000, checkpoint={'seq': 1}, points=[], trades=[closed], path=self.path)
        result = backtest_store.results(run['id'], self.path)
        self.assertEqual(len(result['points']), 1)
        self.assertEqual(len(result['trades']), 1)
        self.assertEqual(result['trades'][0]['status'], 'closed')

    def test_result_curve_keeps_missing_equity_gap_boundaries_when_decimated(self):
        run = backtest_store.create_run('curve gap', {'x': 1}, path=self.path)
        generation = backtest_store.acquire_lease('curve-worker', path=self.path)
        backtest_store.claim_next('curve-worker', generation, path=self.path)
        points = [{'seq': seq, 'time_ms': seq * 900_000, 'spot': 100,
                   'equity_quote': None if 31 <= seq <= 35 else 100 + seq,
                   'equity_btc': None if 31 <= seq <= 35 else 1}
                  for seq in range(201)]
        backtest_store.save_checkpoint(run['id'], 'curve-worker', generation, status='completed',
            progress=1, cursor_ms=200 * 900_000, checkpoint={}, points=points, trades=[], path=self.path)
        curve = backtest_store.result_curve(run['id'], point_limit=100, path=self.path)
        missing = {point['seq'] for point in curve['points'] if point['equity_quote'] is None}
        self.assertIn(31, missing)
        self.assertIn(35, missing)
        self.assertTrue(missing.issubset({31, 33, 35}))

    def test_same_page_changed_content_is_rejected(self):
        args = {'market': 'spot', 'instrument': 'BTC_USDC', 'resolution': '15M',
                'start_ms': 0, 'end_ms': 900000, 'source': 'test', 'status': 'ok',
                'version': 'v1', 'candles': [{'time': 0, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1}]}
        backtest_store.save_page(**args, path=self.path)
        changed = {**args, 'candles': [{'time': 0, 'open': 2, 'high': 2, 'low': 2, 'close': 2, 'volume': 1}]}
        with self.assertRaisesRegex(ValueError, 'divergente'):
            backtest_store.save_page(**changed, path=self.path)

    def test_explicit_cache_limit_never_evicts_earlier_pages(self):
        first = {'market': 'spot', 'instrument': 'BTC_USDC', 'resolution': '15M',
                 'start_ms': 0, 'end_ms': 900_000, 'source': 'test', 'status': 'ok',
                 'version': 'v1', 'candles': [{'time': 0, 'open': 1, 'high': 1,
                                               'low': 1, 'close': 1, 'volume': 1}]}
        backtest_store.save_page(**first, path=self.path, max_cache_bytes=0)
        second = {**first, 'start_ms': 900_000, 'end_ms': 1_800_000,
                  'candles': [{'time': 900, 'open': 2, 'high': 2,
                               'low': 2, 'close': 2, 'volume': 1}]}
        with self.assertRaisesRegex(ValueError, 'Limite explícito'):
            backtest_store.save_page(**second, path=self.path, max_cache_bytes=1)
        with backtest_store.connect(self.path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM backtest_data_pages').fetchone()[0], 1)

    def test_page_payloads_are_losslessly_compressed(self):
        page = {'market': 'options', 'instrument': 'BTC-29DEC26-90000-C', 'resolution': '15M',
                'start_ms': 0, 'end_ms': 900_000 * 256, 'source': 'test', 'status': 'ok',
                'version': 'v1', 'candles': [
                    {'time': index * 900, 'open': 0.04, 'high': 0.04, 'low': 0.04,
                     'close': 0.04, 'volume': 0} for index in range(256)]}
        backtest_store.save_page(**page, path=self.path, max_cache_bytes=0)
        with backtest_store.connect(self.path) as db:
            stored = db.execute('SELECT payload_json FROM backtest_data_pages').fetchone()[0]
        self.assertTrue(stored.startswith('zlib1:'))
        self.assertLess(len(stored), len(backtest_store._canonical(
            {'status': page['status'], 'candles': page['candles']})))
        loaded = backtest_store.read_page(market='options', instrument=page['instrument'],
            resolution='15M', start_ms=0, end_ms=page['end_ms'], path=self.path)
        self.assertEqual(loaded['candles'], page['candles'])

    def test_legacy_json_pages_compress_without_losing_data(self):
        page = {'market': 'options', 'instrument': 'BTC-29DEC26-90000-C', 'resolution': '15M',
                'start_ms': 0, 'end_ms': 900_000, 'source': 'test', 'status': 'ok',
                'version': 'v1', 'candles': [{'time': 0, 'open': 1, 'high': 1,
                    'low': 1, 'close': 1, 'volume': 0}]}
        backtest_store.save_page(**page, path=self.path, max_cache_bytes=0)
        canonical = backtest_store._canonical({'status': page['status'], 'candles': page['candles']})
        with backtest_store.connect(self.path) as db:
            db.execute('UPDATE backtest_data_pages SET payload_json=?', (canonical,))
        migrated = backtest_store.compress_cached_pages(path=self.path, batch_size=1)
        self.assertEqual(migrated['pages_compressed'], 1)
        loaded = backtest_store.read_page(market='options', instrument=page['instrument'],
            resolution='15M', start_ms=0, end_ms=page['end_ms'], path=self.path)
        self.assertEqual(loaded['candles'], page['candles'])

    def test_cache_reads_assemble_covering_and_adjacent_pages_without_refetch(self):
        first = {'market': 'options', 'instrument': 'BTC-29DEC26-90000-C', 'resolution': '15M',
                 'start_ms': 0, 'end_ms': 1_800_000, 'source': 'test', 'status': 'ok',
                 'version': 'v1', 'candles': [
                     {'time': 0, 'open': 1, 'high': 1, 'low': 1, 'close': 1, 'volume': 1},
                     {'time': 900, 'open': 2, 'high': 2, 'low': 2, 'close': 2, 'volume': 2}]}
        backtest_store.save_page(**first, path=self.path, max_cache_bytes=0)
        covered = backtest_store.read_page(market='options', instrument=first['instrument'],
            resolution='15M', start_ms=900_000, end_ms=1_800_000, path=self.path)
        self.assertEqual(covered['candles'], [first['candles'][1]])

        left = {**first, 'instrument': 'BTC-29DEC26-90000-P', 'end_ms': 900_000,
                'candles': [first['candles'][0]]}
        right = {**left, 'start_ms': 900_000, 'end_ms': 1_800_000,
                 'candles': [first['candles'][1]]}
        backtest_store.save_page(**left, path=self.path, max_cache_bytes=0)
        backtest_store.save_page(**right, path=self.path, max_cache_bytes=0)
        assembled = backtest_store.read_page(market='options', instrument=left['instrument'],
            resolution='15M', start_ms=0, end_ms=1_800_000, path=self.path)
        self.assertEqual(assembled['candles'], first['candles'])

    def test_cache_read_with_a_page_gap_misses_instead_of_returning_partial_history(self):
        page = {'market': 'options', 'instrument': 'BTC-29DEC26-90000-C', 'resolution': '15M',
                'start_ms': 0, 'end_ms': 900_000, 'source': 'test', 'status': 'ok',
                'version': 'v1', 'candles': [{'time': 0, 'open': 1, 'high': 1,
                                               'low': 1, 'close': 1, 'volume': 1}]}
        backtest_store.save_page(**page, path=self.path, max_cache_bytes=0)
        self.assertIsNone(backtest_store.read_page(market='options', instrument=page['instrument'],
            resolution='15M', start_ms=0, end_ms=1_800_000, path=self.path))

    def test_failed_run_can_resume_without_stale_error_result(self):
        run = backtest_store.create_run('retry', {'x': 1}, path=self.path)
        with backtest_store.connect(self.path) as db:
            db.execute("UPDATE backtest_runs SET status='failed',error='transient',result_json='{}' WHERE id=?", (run['id'],))
        resumed = backtest_store.request_control(run['id'], 'resume', self.path)
        self.assertEqual(resumed['status'], 'queued')
        self.assertIsNone(resumed['error'])
        self.assertIsNone(resumed['result'])


class BacktestDataCatalogTests(unittest.TestCase):
    def test_requested_timeframes_validate_with_deribit_session_anchors(self):
        from deribit_resolutions import DERIBIT_RESOLUTIONS, interval_seconds
        for resolution in ('15M', '30M', '1H', '2H', '4H'):
            with self.subTest(resolution=resolution):
                start = floor_interval(1_700_000_000_000, resolution)
                step = interval_seconds(resolution) * 1000
                config = normalize_config({'asset': 'spot', 'resolution': resolution,
                    'start_ms': start, 'end_ms': start + 3 * step,
                    'strategy_id': 'support_breakout', 'params': {'window': 3}})
                self.assertEqual(config['resolution'], resolution)
                self.assertEqual((start - DERIBIT_RESOLUTIONS[resolution][3] * 1000) % step, 0)

    def test_perpetual_four_hour_candles_aggregate_hourly_source(self):
        start = floor_interval(1_700_000_000_000, '4H')
        ticks = [start + index * 3_600_000 for index in range(4)]
        response = {'status': 'ok', 'ticks': ticks,
                    'open': [100, 101, 102, 103], 'high': [102, 104, 105, 106],
                    'low': [99, 100, 101, 102], 'close': [101, 102, 103, 104],
                    'volume': [1, 2, 3, 4]}
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = Path(directory) / 'history.sqlite3'
            backtest_store.initialize(path)
            with patch('backtest_data._request', return_value=response) as request:
                page = backtest_data._chart_page('perpetual', 'BTC-PERPETUAL', '4H',
                    start, start + 4 * 3_600_000, db_path=path)
            request.assert_called_once()
        self.assertEqual(request.call_args.args[1]['resolution'], '60')
        self.assertEqual(len(page['candles']), 1)
        self.assertEqual(page['candles'][0], {'time': start // 1000, 'open': 100.0,
            'high': 106.0, 'low': 99.0, 'close': 104.0, 'volume': 10.0})

    def test_daily_and_weekly_anchor_math_remains_available_outside_backtest_catalog(self):
        from deribit_resolutions import DERIBIT_RESOLUTIONS
        self.assertEqual(DERIBIT_RESOLUTIONS['1D'][3], 8 * 3600)
        self.assertEqual(DERIBIT_RESOLUTIONS['1W'][3] % 86_400, 8 * 3600)
        for resolution in ('1D', '1W'):
            start = floor_interval(1_700_000_000_000, resolution)
            self.assertEqual(floor_interval(start, resolution), start)
            with self.assertRaisesRegex(ValueError, 'Timeframe'):
                normalize_config({'asset': 'spot', 'resolution': resolution,
                    'start_ms': start, 'end_ms': start + 2 * RESOLUTIONS[resolution][1] * 1000,
                    'strategy_id': 'support_breakout', 'params': {'window': 3}})
    def test_local_catalog_parses_expiry_and_settlement_currency(self):
        content = (
            'instrument_name,kind,data_publicacao_utc,data_vencimento_utc,vida_contrato_dias,dias_restantes,periodo_liquidacao,strike,option_type,ativo\n'
            'BTC-30OCT26-100000-P,option,2026-09-01 00:00:00 UTC,2026-10-30 08:00:00 UTC,59,29,day,100000,put,True\n'
            'BTC_USDC-30OCT26-100000-C,option,2026-09-01 00:00:00 UTC,2026-10-30 08:00:00 UTC,59,29,day,100000,call,True\n'
        )
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            source = Path(directory) / 'contracts.csv'
            source.write_text(content, encoding='utf-8')
            universe = backtest_data.local_option_universe(source)
        self.assertEqual(len(universe), 2)
        expected_expiry = int(datetime(2026, 10, 30, 8, tzinfo=timezone.utc).timestamp() * 1000)
        self.assertTrue(all(item['expiration_ms'] == expected_expiry for item in universe))
        self.assertEqual({item['settlement_currency'] for item in universe}, {'BTC', 'USDC'})

    def test_live_catalog_reads_active_and_expired_btc_settlements_only(self):
        calls = []

        def response(method, params):
            calls.append(params.copy())
            currency = params['currency']
            if currency == 'BTC':
                return [{'instrument_name': 'BTC-29DEC26-90000-P', 'creation_timestamp': 1,
                         'expiration_timestamp': 2, 'strike': 90000, 'option_type': 'put',
                         'settlement_currency': 'BTC'}]
            return [
                {'instrument_name': 'BTC_USDC-29DEC26-90000-P', 'creation_timestamp': 1,
                 'expiration_timestamp': 2, 'strike': 90000, 'option_type': 'put',
                 'settlement_currency': 'USDC'},
                {'instrument_name': 'ETH_USDC-29DEC26-3000-P', 'creation_timestamp': 1,
                 'expiration_timestamp': 2, 'strike': 3000, 'option_type': 'put',
                 'settlement_currency': 'USDC'},
            ]

        with patch('backtest_data._request', side_effect=response):
            universe = backtest_data.live_option_universe()
        self.assertEqual(len(calls), 4)
        self.assertEqual({call['expired'] for call in calls}, {'true', 'false'})
        self.assertEqual({call['currency'] for call in calls}, {'BTC', 'USDC'})
        self.assertEqual({item['instrument_name'] for item in universe},
                         {'BTC-29DEC26-90000-P', 'BTC_USDC-29DEC26-90000-P'})


class BacktestOptionsExecutionTests(unittest.TestCase):
    def setUp(self):
        self.base = 1_700_000_000 // 900 * 900
        self.bars = [
            {'time': self.base, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 900, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 1800, 'open': 10, 'high': 11, 'low': 9, 'close': 10, 'volume': 1},
            {'time': self.base + 2700, 'open': 9, 'high': 10, 'low': 8, 'close': 8.5, 'volume': 1},
            {'time': self.base + 3600, 'open': 8.4, 'high': 8.8, 'low': 8, 'close': 8.2, 'volume': 1},
        ]

    def _options_config(self):
        return normalize_config({
            'asset': 'options', 'resolution': '15M', 'start_ms': self.base * 1000,
            'end_ms': (self.base + 6300) * 1000, 'strategy_id': 'support_breakout',
            'params': {'window': 3, 'atr_period': 2, 'stop_atr': 2,
                       'reward_risk': 2, 'max_holding_bars': 10},
            'option_structure': 'bear_put_spread', 'settlement_currency': 'BTC',
            'initial_btc': 1, 'initial_quote': 0, 'contracts': 1,
            'target_dte_days': 30, 'min_dte_days': 7, 'max_dte_days': 90,
        })

    def test_long_volatility_scales_contracts_to_debit_budget(self):
        config = normalize_config({
            'asset': 'options', 'resolution': '15M', 'start_ms': self.base * 1000,
            'end_ms': (self.base + 6300) * 1000, 'strategy_id': 'volatility_expansion',
            'option_structure': 'long_straddle', 'settlement_currency': 'BTC',
            'initial_btc': 10, 'initial_quote': 0, 'contracts': 10, 'risk_budget_pct': 5,
        })
        legs = [
            {'instrument_name': 'BTC-29DEC23-10-P', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'put', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
            {'instrument_name': 'BTC-29DEC23-10-C', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'call', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
        ]
        state, trades = _new_checkpoint(config), []
        opened = _open_options(state, config, {'time': self.base, 'open': 100}, legs,
                               [{'open': 0.2}, {'open': 0.2}], Decimal(100), {}, trades)
        self.assertTrue(opened)
        self.assertEqual(trades[0]['contracts_requested'], 10)
        self.assertEqual(trades[0]['contracts_filled'], 1)
        self.assertEqual([leg['signed_contracts'] for leg in trades[0]['legs']], [1, 1])
        self.assertEqual(Decimal(trades[0]['debit_at_entry_quote']), Decimal(40))
        self.assertLessEqual(Decimal(trades[0]['debit_at_entry_quote']),
                             Decimal(trades[0]['risk_budget_quote']))
        self.assertGreaterEqual(Decimal(state['cash_btc']), Decimal(0))

    def test_long_volatility_rejects_when_one_contract_exceeds_budget(self):
        config = normalize_config({
            'asset': 'options', 'resolution': '15M', 'start_ms': self.base * 1000,
            'end_ms': (self.base + 6300) * 1000, 'strategy_id': 'volatility_expansion',
            'option_structure': 'long_straddle', 'settlement_currency': 'BTC',
            'initial_btc': 10, 'initial_quote': 0, 'contracts': 10, 'risk_budget_pct': 5,
        })
        legs = [
            {'instrument_name': 'BTC-29DEC23-10-P', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'put', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
            {'instrument_name': 'BTC-29DEC23-10-C', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'call', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
        ]
        state, trades = _new_checkpoint(config), []
        self.assertFalse(_open_options(state, config, {'time': self.base, 'open': 100}, legs,
                                       [{'open': 1}, {'open': 1}], Decimal(100), {}, trades))
        self.assertEqual(state['counts']['rejected_risk_budget'], 1)
        self.assertEqual(state['counts']['fills'], 0)
        self.assertEqual(Decimal(state['cash_btc']), Decimal(10))

    def test_long_volatility_never_spends_more_than_settlement_currency_balance(self):
        config = normalize_config({
            'asset': 'options', 'resolution': '15M', 'start_ms': self.base * 1000,
            'end_ms': (self.base + 6300) * 1000, 'strategy_id': 'volatility_expansion',
            'option_structure': 'long_straddle', 'settlement_currency': 'BTC',
            'initial_btc': 0, 'initial_quote': 1000, 'contracts': 10, 'risk_budget_pct': 100,
        })
        legs = [
            {'instrument_name': 'BTC-29DEC23-10-P', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'put', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
            {'instrument_name': 'BTC-29DEC23-10-C', 'expiration_ms': 1_800_000_000_000,
             'strike': 10, 'option_type': 'call', 'settlement_currency': 'BTC',
             'contract_size': 1, 'signed_contracts': 10},
        ]
        state, trades = _new_checkpoint(config), []
        opened = _open_options(state, config, {'time': self.base, 'open': 100}, legs,
                               [{'open': 0.2}, {'open': 0.2}], Decimal(100), {}, trades)
        self.assertFalse(opened)
        self.assertEqual(state['counts']['rejected_risk_budget'], 1)
        self.assertEqual(Decimal(state['cash_btc']), Decimal(0))
        self.assertEqual(state['cash_quote'], '1000.0')

    def test_multileg_entry_is_atomic_when_one_leg_has_zero_volume(self):
        config = self._options_config()
        expiry = (self.base + 30 * 86400) * 1000
        legs = [
            {'instrument_name': 'BTC-29DEC23-10-P', 'expiration_ms': expiry, 'strike': 10,
             'option_type': 'put', 'settlement_currency': 'BTC', 'contract_size': 1,
             'signed_contracts': 1},
            {'instrument_name': 'BTC-29DEC23-9-P', 'expiration_ms': expiry, 'strike': 9,
             'option_type': 'put', 'settlement_currency': 'BTC', 'contract_size': 1,
             'signed_contracts': -1},
        ]
        state = _new_checkpoint(config)
        with patch('backtest_runner._select_option_legs', return_value=legs):
            _process_page({}, config, self.bars[:4], state, [], {}, {})
        fill_ms = self.bars[4]['time'] * 1000

        def option_month(name, current_ms, expiry_ms, cfg, cache, db_path=None):
            volume = 0 if name.endswith('9-P') else 1
            return ({current_ms: {'time': current_ms // 1000, 'open': 0.1, 'high': 0.1,
                                  'low': 0.1, 'close': 0.1, 'volume': volume}}, False)

        with patch('backtest_runner._ensure_option_month', side_effect=option_month):
            _process_page({}, config, self.bars[4:], state, [], {}, {})
        self.assertEqual(state['counts']['fills'], 0)
        self.assertEqual(state['counts']['unfilled_zero_volume'], 0)
        self.assertIsNone(state['position'])
        self.assertIsNotNone(state['pending'])
        self.assertEqual(float(state['cash_btc']), 1)

        later_bar = {'time': self.base + 4500, 'open': 8.2, 'high': 8.5,
                     'low': 8.0, 'close': 8.3, 'volume': 1}
        def later_option_month(name, current_ms, expiry_ms, cfg, cache, db_path=None):
            return ({current_ms: {'time': current_ms // 1000, 'open': 0.11, 'high': 0.12,
                                  'low': 0.10, 'close': 0.11, 'volume': 2}}, False)

        with patch('backtest_runner._ensure_option_month', side_effect=later_option_month):
            _, trades, _ = _process_page({}, config, [later_bar], state, [], {}, {})
        self.assertEqual(state['counts']['fills'], 1)
        self.assertEqual(len(trades), 1)
        self.assertEqual(len(trades[0]['legs']), 2)
        self.assertIsNone(state['pending'])

    def test_missing_option_candle_is_not_counted_as_zero_volume(self):
        config = self._options_config()
        expiry = (self.base + 30 * 86400) * 1000
        legs = [{'instrument_name': 'BTC-29DEC23-10-P', 'expiration_ms': expiry, 'strike': 10,
                 'option_type': 'put', 'settlement_currency': 'BTC', 'contract_size': 1,
                 'signed_contracts': 1}]
        state = _new_checkpoint(config)
        with patch('backtest_runner._select_option_legs', return_value=legs):
            _process_page({}, config, self.bars[:4], state, [], {}, {})
        with patch('backtest_runner._ensure_option_month', return_value=({}, False)):
            _process_page({}, config, self.bars[4:], state, [], {}, {})
        self.assertEqual(state['counts']['unfilled_zero_volume'], 0)
        self.assertEqual(state['counts']['unfilled_option_data'], 0)
        self.assertIsNotNone(state['pending'])
        self.assertFalse(state['metrics_valid'])


class BacktestOptionDataRegressionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'backtest.sqlite3'
        backtest_store.initialize(self.path)
        self.start = 1_700_000_000 // 900 * 900_000

    def test_invalid_option_prices_are_missing_and_never_cached_as_fills(self):
        # Reproduz a Deribit: OHLC zero com e sem volume, além de OHLC incoerente.
        response = {'status': 'ok', 'ticks': [self.start + i * 900_000 for i in range(5)],
                    'open': [0, 0, .1, .1, .1], 'high': [0, 0, .1, .1, .1],
                    'low': [0, 0, .1, .2, .1], 'close': [0, 0, .1, .1, .1],
                    'volume': [1000, 0, 0, 1, 2]}
        with patch('backtest_data._request', return_value=response):
            page = backtest_data._chart_page('options', 'BTC-29DEC23-100000-P', '15M',
                self.start, self.start + 5 * 900_000, db_path=self.path)
        self.assertEqual([bar['time'] * 1000 for bar in page['candles']],
                         [self.start + 2 * 900_000, self.start + 4 * 900_000])
        self.assertIn('excluded_invalid_ohlc:3', page['version'])
        with patch('backtest_data._request', side_effect=AssertionError('Cache não reutilizado')):
            cached = backtest_data._chart_page('options', 'BTC-29DEC23-100000-P', '15M',
                self.start, self.start + 5 * 900_000, db_path=self.path)
        self.assertEqual(cached['candles'], page['candles'])

    def test_zero_spot_price_still_rejects_the_base_series(self):
        response = {'status': 'ok', 'ticks': [self.start], 'open': [0], 'high': [0],
                    'low': [0], 'close': [0], 'volume': [1]}
        with patch('backtest_data._request', return_value=response):
            with self.assertRaises(backtest_data.DataUnavailable):
                backtest_data._chart_page('spot', 'BTC_USDC', '15M', self.start,
                    self.start + 900_000, db_path=self.path)

    def test_retryable_rpc_errors_retry_without_treating_them_as_empty_data(self):
        for code in (10028, 10040, 10047, 13028):
            with self.subTest(code=code):
                responses = [io.StringIO(json.dumps({'error': {'code': code, 'message': 'retry'}})),
                             io.StringIO(json.dumps({'result': {'status': 'ok'}}))]
                with patch('backtest_data.urlopen', side_effect=responses) as request, \
                     patch('backtest_data.time.sleep'):
                    result = backtest_data._request('get_tradingview_chart_data', {})
                self.assertEqual(result, {'status': 'ok'})
                self.assertEqual(request.call_count, 2)

    def test_nonretryable_rpc_error_retains_the_api_code(self):
        response = io.StringIO(json.dumps({'error': {'code': -32602, 'message': 'invalid params'}}))
        with patch('backtest_data.urlopen', return_value=response) as request, \
             patch('backtest_data.time.sleep'):
            with self.assertRaisesRegex(backtest_data.DataUnavailable, '-32602'):
                backtest_data._request('get_tradingview_chart_data', {})
        self.assertEqual(request.call_count, 1)


class BacktestAllOptionPresetsTests(unittest.TestCase):
    def setUp(self):
        self.start = 1_700_000_000 // 900 * 900_000
        self.expiry = self.start + 30 * 86_400_000

    def config(self, structure, currency):
        return normalize_config({'asset': 'options', 'resolution': '15M',
            'start_ms': self.start, 'end_ms': self.start + 8 * 900_000,
            'strategy_id': 'support_breakout', 'params': {'window': 3, 'atr_period': 2},
            'option_structure': structure, 'settlement_currency': currency})

    def universe(self, currency):
        prefix = 'BTC' if currency == 'BTC' else 'BTC_USDC'
        return [{'instrument_name': f'{prefix}-29DEC23-{strike}-{suffix}',
                 'observed_ms': self.start - 1, 'expiration_ms': self.expiry,
                 'strike': strike, 'option_type': side, 'settlement_currency': currency,
                 'contract_size': 1 if currency == 'BTC' else .01,
                 'creation_timestamp': self.start - 1, 'expiration_timestamp': self.expiry}
                for strike in range(70, 121, 5) for side, suffix in [('put', 'P'), ('call', 'C')]]

    def test_all_six_presets_in_both_currencies_select_fill_and_close(self):
        for structure, spec in OPTION_STRUCTURES.items():
            for currency in ('BTC', 'USDC'):
                with self.subTest(preset=structure, currency=currency):
                    config = self.config(structure, currency)
                    universe = self.universe(currency)
                    metadata = {leg['instrument_name']: leg for leg in universe}
                    legs = _select_option_legs(config, universe, metadata, 100,
                                               self.start, self.start + 900_000)
                    self.assertIsNotNone(legs)
                    self.assertEqual(len(legs), len(spec['legs']))
                    self.assertEqual([leg['signed_contracts'] for leg in legs],
                                     [leg['position'] for leg in spec['legs']])
                    for i, leg in enumerate(legs):
                        for j, previous in enumerate(legs[:i]):
                            if spec['legs'][i]['side'] == spec['legs'][j]['side']:
                                self.assertEqual(leg['strike'] > previous['strike'],
                                    spec['legs'][i]['moneyness_pct'] > spec['legs'][j]['moneyness_pct'])
                    state, trades = _new_checkpoint(config), []
                    opening = [{'open': .01 if currency == 'BTC' else 1} for _ in legs]
                    bar = {'time': self.start // 1000, 'open': 100}
                    self.assertTrue(_open_options(state, config, bar, legs, opening,
                                                  Decimal(100), {}, trades))
                    closing = [{'open': .02 if currency == 'BTC' else 2} for _ in legs]
                    self.assertTrue(_close_options(state, config, bar, closing,
                                                    'test_exit', Decimal(100), trades))
                    expected = sum(Decimal(leg['signed_contracts']) * Decimal(str(leg['contract_size']))
                                   * (Decimal(str(exit_bar['open'])) - Decimal(str(entry['open'])))
                                   for leg, entry, exit_bar in zip(legs, opening, closing))
                    self.assertEqual(Decimal(trades[-1]['pnl_native']), expected)
                    self.assertIsNone(state['position'])

    def test_sparse_strike_grid_cannot_invert_a_bear_call_spread(self):
        config = self.config('bear_call_spread', 'BTC')
        universe = [leg for leg in self.universe('BTC')
                    if leg['option_type'] == 'call' and leg['strike'] in (100, 110)]
        metadata = {leg['instrument_name']: leg for leg in universe}
        self.assertIsNone(_select_option_legs(config, universe, metadata, 108,
                                             self.start, self.start + 900_000))

    def test_official_expiry_clears_a_pending_exit(self):
        config = self.config('long_put', 'BTC')
        state = _new_checkpoint(config)
        leg = {**self.universe('BTC')[0], 'signed_contracts': 1,
               'expiration_ms': self.start, 'expiration_timestamp': self.start}
        _open_options(state, config, {'time': self.start // 1000, 'open': 100},
                      [leg], [{'open': .01}], Decimal(100), {}, [])
        state['pending'] = {'kind': 'options', 'action': 'exit_short', 'reason': 'maximum_holding_time'}
        bar = {'time': self.start // 1000, 'open': 100, 'high': 101,
               'low': 99, 'close': 100, 'volume': 1}
        with patch('backtest_data.delivery_price', return_value=100):
            _, trades, stopped = _process_page({}, config, [bar], state, [], {}, {})
        self.assertFalse(stopped)
        self.assertIsNone(state['pending'])
        self.assertIsNone(state['position'])
        self.assertEqual(trades[0]['status'], 'settled')


class BacktestWorkerProgressTests(unittest.TestCase):
    def test_progress_uses_the_full_period_across_month_boundaries(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as directory:
            path = str(Path(directory) / 'backtest.sqlite3')
            backtest_store.initialize(path)
            start = int(datetime(2025, 1, 31, tzinfo=timezone.utc).timestamp() * 1000)
            config = normalize_config({'asset': 'spot', 'strategy_id': 'support_breakout',
                                       'start_ms': start, 'end_ms': start + 3 * 86_400_000})
            backtest_store.create_run('months', config, path=path)
            worker = BacktestWorker(path)
            generation = backtest_store.acquire_lease(worker.owner, path=path)
            run = backtest_store.claim_next(worker.owner, generation, path=path)
            def pages(market, instrument, resolution, begin, end, **kwargs):
                bars = [{'time': t // 1000, 'open': 100, 'high': 101,
                         'low': 99, 'close': 100, 'volume': 1}
                        for t in range(begin, end, 900_000)]
                yield begin, end, {'status': 'ok', 'candles': bars}
            with patch('backtest_data.iter_candle_pages', side_effect=pages), \
                 patch('backtest_store.save_checkpoint', wraps=backtest_store.save_checkpoint) as save:
                worker._process(run, generation)
            progress = [call.kwargs['progress'] for call in save.call_args_list]
            self.assertEqual(progress, [1 / 3, 1, 1])

    def test_network_work_is_wrapped_by_an_independent_lease_heartbeat(self):
        worker = BacktestWorker('unused.sqlite3')
        with patch('backtest_runner.threading.Event') as event_type, \
             patch('backtest_runner.threading.Thread') as thread_type, \
             patch('backtest_store.heartbeat_lease', return_value=True) as renew:
            event_type.return_value.wait.side_effect = [False, True]
            with worker._lease_heartbeat(7):
                target = thread_type.call_args.kwargs['target']
                target()
            renew.assert_called_once_with(worker.owner, 7, path='unused.sqlite3')
            thread_type.return_value.start.assert_called_once()
            event_type.return_value.set.assert_called_once()


if __name__ == '__main__':
    unittest.main()
