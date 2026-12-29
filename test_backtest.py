import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import backtest_store
import backtest_data
from backtest_engine import atr, rsi, strategy_signal, validate_candle
from backtest_runner import _margin_rate, _metrics, _new_checkpoint, _process_page
from backtest_service import catalog, normalize_config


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

    def test_catalog_exposes_all_six_signals_and_structures(self):
        result = catalog()
        self.assertEqual(len(result['strategies']), 6)
        self.assertEqual(len(result['option_structures']), 6)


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

    def test_failed_run_can_resume_without_stale_error_result(self):
        run = backtest_store.create_run('retry', {'x': 1}, path=self.path)
        with backtest_store.connect(self.path) as db:
            db.execute("UPDATE backtest_runs SET status='failed',error='transient',result_json='{}' WHERE id=?", (run['id'],))
        resumed = backtest_store.request_control(run['id'], 'resume', self.path)
        self.assertEqual(resumed['status'], 'queued')
        self.assertIsNone(resumed['error'])
        self.assertIsNone(resumed['result'])


class BacktestDataCatalogTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
