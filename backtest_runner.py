"""Worker determinístico com batches, ledger, checkpoints e replay seguro."""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import math
import threading
import time
import uuid
from typing import Any, Iterator

import backtest_data as data
import backtest_store as store
from backtest_engine import OPTION_STRUCTURES, RESOLUTIONS, strategy_signal
from deribit_resolutions import ceil_interval, floor_interval


def _d(value: Any) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError('Valor financeiro inválido no ledger.') from exc
    if not result.is_finite():
        raise ValueError('Valor financeiro não finito no ledger.')
    return result


def _s(value: Decimal) -> str:
    return format(value, 'f')


def _month_bounds(timestamp_ms: int) -> tuple[int, int]:
    instant = datetime.fromtimestamp(timestamp_ms / 1000, timezone.utc)
    start = datetime(instant.year, instant.month, 1, tzinfo=timezone.utc)
    if instant.month == 12:
        end = datetime(instant.year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(instant.year, instant.month + 1, 1, tzinfo=timezone.utc)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000)


def _new_checkpoint(config: dict[str, Any]) -> dict[str, Any]:
    return {'schema_version': 1, 'cursor_ms': None, 'seq': 0, 'history': [], 'position': None,
            'pending': None, 'cash_btc': str(_d(config['initial_btc'])),
            'cash_quote': str(_d(config['initial_quote'])), 'last_marks': {},
            'initial_equity_quote': None,
            'fees_btc': '0', 'fees_quote': '0', 'borrow_cost_quote': '0',
            'peak_equity_quote': None, 'max_drawdown': '0', 'metrics_valid': True,
            'risk_status': 'not_applicable', 'warnings': [],
            'counts': {'signals': 0, 'fills': 0, 'unfilled_zero_volume': 0,
                       'unfilled_option_data': 0, 'unfilled_end_of_test': 0,
                       'rejected_inventory': 0, 'rejected_margin': 0,
                       'rejected_contract': 0, 'rejected_risk_budget': 0,
                       'missing_option_mark': 0,
                       'margin_shortfall_observations': 0}}


def _append_warning(state: dict[str, Any], warning: str) -> None:
    if warning not in state['warnings']:
        state['warnings'].append(warning)


def _margin_rate(option_type: str, strike: Decimal, index: Decimal, mark: Decimal,
                 currency: str) -> Decimal:
    # Deribit Standard Margin, per instrument, using the BTC_USDC spot close as
    # an explicitly approximate historical index proxy (not historical mark data).
    strike, index, mark = _d(strike), _d(index), _d(mark)
    if option_type not in {'call', 'put'} or index <= 0 or strike <= 0 or mark < 0:
        raise ValueError('Entrada de margem inválida.')
    if currency == 'BTC' and option_type == 'call':
        otm = max((strike - index) / index, Decimal(0))
        initial = max(Decimal('0.15') - otm, Decimal('0.10')) + mark
        maintenance = Decimal('0.075') + mark
    elif currency == 'BTC':
        otm = max((index - strike) / index, Decimal(0))
        initial = max(Decimal('0.15') - otm, Decimal('0.10')) + mark
        maintenance = max(Decimal('0.075'), Decimal('0.075') * mark) + mark
    elif currency == 'USDC' and option_type == 'call':
        otm = max(strike - index, Decimal(0))
        initial = max(Decimal('0.15') - otm / index, Decimal('0.10')) * index + mark
        maintenance = Decimal('0.075') * index + mark
    elif currency == 'USDC':
        otm = max(index - strike, Decimal(0))
        initial = max((Decimal('0.15') - otm / index) * index, Decimal('0.10') * strike) + mark
        maintenance = Decimal('0.075') * min(index, strike) + mark
    else:
        raise ValueError('Moeda de margem não suportada.')
    return max(initial, maintenance)


def _option_mark_value(position: dict[str, Any], state: dict[str, Any], now_ms: int,
                       max_age_ms: int, spot: Decimal) -> tuple[Decimal | None, Decimal | None]:
    native = Decimal(0)
    margin_required = Decimal(0)
    for leg in position['legs']:
        mark = state['last_marks'].get(leg['instrument_name'])
        if not mark or now_ms - int(mark['time_ms']) > max_age_ms:
            return None, None
        price = _d(mark['price'])
        signed = int(leg['signed_contracts'])
        size = _d(leg['contract_size'])
        native += Decimal(signed) * size * price
        if signed < 0:
            margin_required += Decimal(abs(signed)) * size * _margin_rate(
                leg['option_type'], _d(leg['strike']), spot, price,
                position['settlement_currency'])
    return native, margin_required


def _equity(state: dict[str, Any], spot: Decimal, config: dict[str, Any],
            now_ms: int) -> tuple[Decimal | None, Decimal | None, str]:
    cash_btc, cash_quote = _d(state['cash_btc']), _d(state['cash_quote'])
    option_value = Decimal(0)
    risk_status = 'not_applicable'
    position = state.get('position')
    if position and position['kind'] == 'options':
        native, margin = _option_mark_value(position, state, now_ms,
                                             config['max_mark_age_minutes'] * 60_000, spot)
        if native is None or margin is None:
            state['metrics_valid'] = False
            state['counts']['missing_option_mark'] += 1
            _append_warning(state, 'mark_stale_or_missing')
            return None, None, 'mark_unavailable'
        if position['settlement_currency'] == 'BTC':
            option_value = native * spot
            equity_native = cash_btc + native
            risk_status = ('budgeted_long_debit' if config['strategy_id'] == 'volatility_expansion'
                           else 'estimated_margin')
        else:
            option_value = native
            equity_native = cash_quote + native
            risk_status = ('budgeted_long_debit' if config['strategy_id'] == 'volatility_expansion'
                           else 'estimated_margin')
        if equity_native < margin:
            risk_status = 'estimated_margin_shortfall'
            state['counts']['margin_shortfall_observations'] += 1
            _append_warning(state, 'estimated_margin_shortfall_no_historical_liquidation_model')
    quote_equity = cash_quote + cash_btc * spot + option_value
    if not quote_equity.is_finite():
        state['metrics_valid'] = False
        return None, None, 'equity_unavailable'
    btc_equity = quote_equity / spot if spot > 0 else None
    peak = _d(state['peak_equity_quote']) if state['peak_equity_quote'] is not None else quote_equity
    if quote_equity > peak:
        peak = quote_equity
    state['peak_equity_quote'] = _s(peak)
    drawdown = (peak - quote_equity) / peak if peak > 0 else Decimal(0)
    if drawdown > _d(state['max_drawdown']):
        state['max_drawdown'] = _s(drawdown)
    state['risk_status'] = risk_status
    return quote_equity, btc_equity, risk_status


def _select_option_legs(config: dict[str, Any], universe: list[dict[str, Any]],
                        metadata_cache: dict[str, dict[str, Any]], spot: float,
                        signal_ms: int, fill_ms: int) -> list[dict[str, Any]] | None:
    structure = OPTION_STRUCTURES[config['option_structure']]
    currency = config['settlement_currency']
    eligible = [item for item in universe if item.get('settlement_currency') == currency
                and item['observed_ms'] <= signal_ms and item['expiration_ms'] > fill_ms]
    expirations = sorted({item['expiration_ms'] for item in eligible})
    expirations = [expiry for expiry in expirations
                   if config['min_dte_days'] <= (expiry - signal_ms) / 86_400_000 <= config['max_dte_days']]
    expirations.sort(key=lambda expiry: (abs((expiry - signal_ms) / 86_400_000 - config['target_dte_days']), expiry))
    for expiry in expirations:
        selected = []
        valid = True
        for leg in structure['legs']:
            side = leg['side']
            target = spot * (1 + (leg['moneyness_pct'] + config.get('moneyness_adjustment_pct', 0)) / 100)
            selected_names = {item['instrument_name'] for item in selected}
            candidates = [item for item in eligible if item['expiration_ms'] == expiry
                          and item['option_type'] == side and item['instrument_name'] not in selected_names]
            # A grade disponível não pode inverter o spread quando dois alvos
            # arredondam para o mesmo strike. Mantém a ordem definida no preset.
            for previous, previous_spec in zip(selected, structure['legs']):
                if previous_spec['side'] != side:
                    continue
                if leg['moneyness_pct'] > previous_spec['moneyness_pct']:
                    candidates = [item for item in candidates if item['strike'] > previous['strike']]
                elif leg['moneyness_pct'] < previous_spec['moneyness_pct']:
                    candidates = [item for item in candidates if item['strike'] < previous['strike']]
            if not candidates:
                valid = False
                break
            contract = min(candidates, key=lambda item: (abs(item['strike'] - target), item['strike'], item['instrument_name']))
            name = contract['instrument_name']
            metadata = metadata_cache.get(name)
            if metadata is None:
                try:
                    metadata = data.instrument_metadata(name)
                except (ValueError, RuntimeError, OSError):
                    valid = False
                    break
                metadata_cache[name] = metadata
            creation = metadata.get('creation_timestamp')
            if (type(creation) is not int or creation > signal_ms
                    or metadata['settlement_currency'] != currency or metadata.get('strike') != contract['strike']
                    or metadata.get('option_type') != side or metadata.get('expiration_timestamp') != expiry):
                valid = False
                break
            selected.append({**contract, **metadata,
                             'signed_contracts': int(leg['position']) * config['contracts']})
        if valid and len(selected) == len(structure['legs']):
            return selected
    return None


def _ensure_option_month(name: str, current_ms: int, expiry_ms: int, config: dict[str, Any],
                         cache: dict[tuple[str, int, int], tuple[dict[int, dict[str, Any]], bool]],
                         db_path: str | None = None) -> tuple[dict[int, dict[str, Any]], bool]:
    month_start, month_end = _month_bounds(current_ms)
    start = max(ceil_interval(month_start, config['resolution']), config['start_ms'])
    end = ceil_interval(min(month_end, config['end_ms'], expiry_ms), config['resolution'])
    key = (name, start, end)
    if key in cache:
        return cache[key]
    bars: dict[int, dict[str, Any]] = {}
    unavailable = False
    if end > start:
        for _, _, page in data.iter_candle_pages('options', name, config['resolution'], start, end,
                                                 db_path=db_path):
            if page['status'] == 'ok':
                for candle in page['candles']:
                    bars[candle['time'] * 1000] = candle
            else:
                unavailable = True
    cache[key] = (bars, unavailable)
    return bars, unavailable


def _leg_candles(legs: list[dict[str, Any]], current_ms: int, config: dict[str, Any],
                 cache: dict[tuple[str, int, int], tuple[dict[int, dict[str, Any]], bool]],
                 db_path: str | None = None) -> tuple[list[dict[str, Any]] | None, str | None]:
    found = []
    missing_reason = None
    zero_volume = False
    for leg in legs:
        bars, unavailable = _ensure_option_month(leg['instrument_name'], current_ms,
                                                 int(leg['expiration_ms']), config, cache, db_path)
        candle = bars.get(current_ms)
        if not candle:
            missing_reason = missing_reason or ('unavailable' if unavailable else 'missing_trade')
        elif candle['volume'] <= 0:
            zero_volume = True
        else:
            found.append(candle)
    if missing_reason:
        return None, missing_reason
    if zero_volume:
        return None, 'zero_volume'
    return found, None


def _finish_unfilled_option_entry(state: dict[str, Any], pending: dict[str, Any], *, end_of_test: bool = False) -> None:
    if pending.get('had_unknown_data'):
        state['counts']['unfilled_option_data'] += 1
        state['metrics_valid'] = False
        _append_warning(state, 'option_entry_trade_data_unavailable_or_missing')
    elif pending.get('saw_zero_volume'):
        state['counts']['unfilled_zero_volume'] += 1
    else:
        state['counts']['unfilled_end_of_test'] += 1
    if end_of_test:
        _append_warning(state, 'pending_entry_not_executed_before_end_of_test')


def _fee(value: Decimal, rate_pct: float) -> Decimal:
    return abs(value) * _d(rate_pct) / Decimal(100)


def _slipped(price: Decimal, side: int, slippage_bps: float) -> Decimal:
    fraction = _d(slippage_bps) / Decimal(10_000)
    return price * (Decimal(1) + fraction if side > 0 else Decimal(1) - fraction)


def _append_trade(state: dict[str, Any], trade: dict[str, Any], trades: list[dict[str, Any]]) -> None:
    trade['trade_id'] = f"trade-{trade['entry_ms']}-{state['counts']['fills']}"
    trades.append(trade)


def _open_spot(state: dict[str, Any], config: dict[str, Any], bar: dict[str, Any],
               signal: dict[str, Any], trades: list[dict[str, Any]]) -> bool:
    price = _slipped(_d(bar['open']), -1, config['slippage_bps'])
    equity_quote = _d(state['cash_quote']) + _d(state['cash_btc']) * price
    qty = equity_quote * _d(config['position_size_pct']) / Decimal(100) / price
    if config['spot_model'] == 'inventory':
        qty = min(qty, max(Decimal(0), _d(state['cash_btc'])))
    if qty <= 0:
        state['counts']['rejected_inventory'] += 1
        return False
    notional = qty * price
    fee = _fee(notional, config['fee_rate_pct'])
    state['cash_btc'] = _s(_d(state['cash_btc']) - qty)
    state['cash_quote'] = _s(_d(state['cash_quote']) + notional - fee)
    state['fees_quote'] = _s(_d(state['fees_quote']) + fee)
    stop = price + _d(signal.get('stop_distance') or 0)
    target = _d(signal['target_price']) if signal.get('target_price') else None
    if target is None and signal.get('reward_risk'):
        target = price - _d(signal['stop_distance']) * _d(signal['reward_risk'])
    trade = {'entry_ms': bar['time'] * 1000, 'exit_ms': None, 'status': 'open',
             'market': 'spot', 'model': config['spot_model'], 'side': 'sell_then_rebuy',
             'qty_btc': _s(qty), 'entry_price': _s(price), 'exit_price': None,
             'entry_fee_quote': _s(fee), 'exit_fee_quote': '0', 'pnl_quote': None,
             'reason_entry': signal.get('reason'), 'reason_exit': None}
    _append_trade(state, trade, trades)
    state['position'] = {'kind': 'spot', 'trade': trade, 'qty_btc': _s(qty),
                         'entry_price': _s(price), 'entry_ms': bar['time'] * 1000,
                         'stop_price': _s(stop), 'target_price': _s(target) if target else None,
                         'bars_held': 0}
    state['counts']['fills'] += 1
    return True


def _close_spot(state: dict[str, Any], bar: dict[str, Any], price: Decimal,
                reason: str, config: dict[str, Any], trades: list[dict[str, Any]]) -> None:
    position = state['position']
    qty = _d(position['qty_btc'])
    cost = qty * price
    fee = _fee(cost, config['fee_rate_pct'])
    state['cash_btc'] = _s(_d(state['cash_btc']) + qty)
    state['cash_quote'] = _s(_d(state['cash_quote']) - cost - fee)
    state['fees_quote'] = _s(_d(state['fees_quote']) + fee)
    trade = position['trade']
    trade.update(exit_ms=bar['time'] * 1000, status='closed', exit_price=_s(price),
                 exit_fee_quote=_s(fee), pnl_quote=_s(qty * (_d(trade['entry_price']) - price)
                 - _d(trade['entry_fee_quote']) - fee), reason_exit=reason)
    trades.append(trade)
    state['position'] = None


def _open_options(state: dict[str, Any], config: dict[str, Any], bar: dict[str, Any],
                  legs: list[dict[str, Any]], leg_bars: list[dict[str, Any]], spot: Decimal,
                  signal: dict[str, Any], trades: list[dict[str, Any]]) -> bool:
    legs = [dict(leg) for leg in legs]
    currency = config['settlement_currency']
    cash_key = 'cash_btc' if currency == 'BTC' else 'cash_quote'
    slippage = config['slippage_bps']
    fee_rate = config['fee_rate_pct']
    records = []
    next_cash = _d(state[cash_key])
    fees = Decimal(0)
    margin = Decimal(0)
    requested_contracts = int(config['contracts'])
    risk_limited = config['strategy_id'] == 'volatility_expansion'
    filled_contracts = requested_contracts
    risk_budget_quote = None
    debit_quote = Decimal(0)
    if risk_limited:
        unit_cost_quote = Decimal(0)
        for leg, candle in zip(legs, leg_bars):
            signed = int(leg['signed_contracts'])
            if signed <= 0 or signed % requested_contracts:
                raise ValueError('Estrutura de expansão de volatilidade precisa ter pernas compradas e contratos-base inteiros.')
            fill = _slipped(_d(candle['open']), signed, slippage)
            size = _d(leg['contract_size'])
            unit_cost = (Decimal(signed // requested_contracts) * size * fill
                         * (Decimal(1) + _d(fee_rate) / Decimal(100)))
            unit_cost_quote += unit_cost * (spot if currency == 'BTC' else Decimal(1))
        equity_quote = _d(state['cash_quote']) + _d(state['cash_btc']) * spot
        risk_budget_quote = equity_quote * _d(config.get('risk_budget_pct', 5)) / Decimal(100)
        available_quote = _d(state[cash_key]) * (spot if currency == 'BTC' else Decimal(1))
        if unit_cost_quote <= 0 or risk_budget_quote <= 0 or available_quote <= 0:
            state['counts']['rejected_risk_budget'] += 1
            return False
        by_budget = int(risk_budget_quote // unit_cost_quote)
        by_cash = int(available_quote // unit_cost_quote)
        filled_contracts = min(requested_contracts, by_budget, by_cash)
        if filled_contracts < 1:
            state['counts']['rejected_risk_budget'] += 1
            return False
        debit_quote = unit_cost_quote * filled_contracts
        for leg in legs:
            leg['signed_contracts'] = (int(leg['signed_contracts']) // requested_contracts) * filled_contracts
    for leg, candle in zip(legs, leg_bars):
        signed = int(leg['signed_contracts'])
        fill = _slipped(_d(candle['open']), signed, slippage)
        size = _d(leg['contract_size'])
        premium = Decimal(abs(signed)) * size * fill
        fee = _fee(premium, fee_rate)
        next_cash -= Decimal(signed) * size * fill + fee
        fees += fee
        if signed < 0:
            margin += Decimal(abs(signed)) * size * _margin_rate(
                leg['option_type'], _d(leg['strike']), spot, fill, currency)
        records.append({**leg, 'entry_price': _s(fill), 'last_mark_price': _s(fill),
                        'last_mark_ms': bar['time'] * 1000, 'entry_fee': _s(fee)})
    if next_cash < margin:
        state['counts']['rejected_margin'] += 1
        return False
    state[cash_key] = _s(next_cash)
    state['fees_btc' if currency == 'BTC' else 'fees_quote'] = _s(
        _d(state['fees_btc' if currency == 'BTC' else 'fees_quote']) + fees)
    trade = {'entry_ms': bar['time'] * 1000, 'exit_ms': None, 'status': 'open',
             'market': 'options', 'structure': config['option_structure'],
             'settlement_currency': currency, 'legs': [], 'entry_fees': _s(fees),
             'exit_fees': '0', 'pnl_native': None, 'pnl_quote': None,
             'reason_entry': signal.get('reason'), 'reason_exit': None,
             'factor_score': signal.get('factor_score'),
             'factor_values': signal.get('factor_values', {}),
             'contracts_requested': requested_contracts,
             'contracts_filled': filled_contracts,
             'risk_budget_quote': _s(risk_budget_quote) if risk_budget_quote is not None else None,
             'debit_at_entry_quote': _s(debit_quote) if risk_limited else None,
             'margin_model': ('Débito da estrutura comprada limitado pelo orçamento configurado'
                              if risk_limited else 'Deribit Standard Margin estimado, sem offsets entre pernas')}
    for leg in records:
        trade['legs'].append({'instrument_name': leg['instrument_name'], 'side': leg['option_type'],
                              'signed_contracts': leg['signed_contracts'], 'strike': leg['strike'],
                              'expiry_ms': leg['expiration_ms'], 'entry_price': leg['entry_price'],
                              'contract_size': leg['contract_size']})
        state['last_marks'][leg['instrument_name']] = {'price': leg['entry_price'],
                                                      'time_ms': bar['time'] * 1000}
    _append_trade(state, trade, trades)
    stop = _d(signal.get('stop_distance') or 0)
    target = _d(signal['target_price']) if signal.get('target_price') is not None else None
    if target is None and signal.get('reward_risk') and stop > 0:
        target = _d(bar['open']) - stop * _d(signal['reward_risk'])
    state['position'] = {'kind': 'options', 'trade': trade, 'legs': records,
                         'settlement_currency': currency, 'entry_ms': bar['time'] * 1000,
                         'underlying_entry': _s(_d(signal.get('underlying_price', bar['open']))), 'stop_distance': _s(stop),
                         'target_price': _s(target) if target is not None else None, 'bars_held': 0}
    state['risk_status'] = 'budgeted_long_debit' if risk_limited else 'estimated_margin'
    state['counts']['fills'] += 1
    return True


def _close_options(state: dict[str, Any], config: dict[str, Any], bar: dict[str, Any],
                   leg_bars: list[dict[str, Any]], reason: str, spot: Decimal,
                   trades: list[dict[str, Any]]) -> bool:
    position = state['position']
    currency = position['settlement_currency']
    cash_key = 'cash_btc' if currency == 'BTC' else 'cash_quote'
    native_pnl = Decimal(0)
    fees = Decimal(0)
    exit_records = []
    for leg, candle in zip(position['legs'], leg_bars):
        signed = int(leg['signed_contracts'])
        size = _d(leg['contract_size'])
        price = _slipped(_d(candle['open']), -signed, config['slippage_bps'])
        premium = Decimal(abs(signed)) * size * price
        fee = _fee(premium, config['fee_rate_pct'])
        state[cash_key] = _s(_d(state[cash_key]) + Decimal(signed) * size * price - fee)
        native_pnl += Decimal(signed) * size * (price - _d(leg['entry_price'])) - _d(leg['entry_fee']) - fee
        fees += fee
        exit_records.append({'instrument_name': leg['instrument_name'], 'exit_price': _s(price), 'fee': _s(fee)})
    fee_key = 'fees_btc' if currency == 'BTC' else 'fees_quote'
    state[fee_key] = _s(_d(state[fee_key]) + fees)
    trade = position['trade']
    native_to_quote = native_pnl * spot if currency == 'BTC' else native_pnl
    trade.update(exit_ms=bar['time'] * 1000, status='closed', exit_fees=_s(fees),
                 pnl_native=_s(native_pnl), pnl_quote=_s(native_to_quote),
                 exit_legs=exit_records, reason_exit=reason)
    trades.append(trade)
    state['position'] = None
    state['risk_status'] = 'estimated_margin'
    return True


def _settle_options(state: dict[str, Any], position: dict[str, Any], settlement_price: float,
                    time_ms: int, trades: list[dict[str, Any]]) -> None:
    native_pnl = Decimal(0)
    currency = position['settlement_currency']
    cash_key = 'cash_btc' if currency == 'BTC' else 'cash_quote'
    settle = _d(settlement_price)
    for leg in position['legs']:
        strike, signed, size = _d(leg['strike']), int(leg['signed_contracts']), _d(leg['contract_size'])
        if leg['option_type'] == 'put':
            intrinsic_quote = max(strike - settle, Decimal(0))
        else:
            intrinsic_quote = max(settle - strike, Decimal(0))
        payoff = intrinsic_quote / settle if currency == 'BTC' else intrinsic_quote
        flow = Decimal(signed) * size * payoff
        state[cash_key] = _s(_d(state[cash_key]) + flow)
        native_pnl += flow - Decimal(signed) * size * _d(leg['entry_price']) - _d(leg['entry_fee'])
    trade = position['trade']
    trade.update(exit_ms=time_ms, status='settled', settlement_price=_s(settle),
                 pnl_native=_s(native_pnl), pnl_quote=_s(native_pnl * settle if currency == 'BTC' else native_pnl),
                 reason_exit='official_deribit_delivery_price')
    trades.append(trade)
    state['position'] = None


def _process_page(run: dict[str, Any], config: dict[str, Any], bars: list[dict[str, Any]],
                  state: dict[str, Any], universe: list[dict[str, Any]],
                  metadata_cache: dict[str, dict[str, Any]],
                  option_cache: dict[tuple[str, int, int], tuple[dict[int, dict[str, Any]], bool]],
                  db_path: str | None = None,
                  reference_bars: list[dict[str, Any]] | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    points: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    step_ms = RESOLUTIONS[config['resolution']][1] * 1000
    max_history = 2000
    stopped = False
    reference_by_time = ({item['time']: item for item in reference_bars}
                         if reference_bars is not None else None)
    for bar in bars:
        now_ms = bar['time'] * 1000
        signal_bar = reference_by_time.get(bar['time']) if reference_by_time is not None else bar
        if signal_bar is None:
            raise data.DataUnavailable(f'Preço de referência ausente no candle {bar["time"]}.')
        if state['cursor_ms'] is not None and now_ms <= state['cursor_ms']:
            continue
        safe_state = deepcopy(state)
        if state['initial_equity_quote'] is None:
            state['initial_equity_quote'] = _s(_d(state['cash_quote']) + _d(state['cash_btc']) * _d(bar['open']))
        spot = _d(bar['close'])
        position = state.get('position')

        # Liquidação de opções usa apenas o preço oficial de entrega Deribit.
        if position and position['kind'] == 'options':
            expiries = {int(leg['expiration_ms']) for leg in position['legs']}
            due = min(expiries)
            if now_ms >= due:
                try:
                    settlement = data.delivery_price(due, position['settlement_currency'], db_path=db_path)
                except data.DataUnavailable:
                    settlement = None
                if settlement is None:
                    state.clear(); state.update(safe_state)
                    state['error'] = f'Preço oficial de liquidação Deribit indisponível para {due}; posição preservada no checkpoint.'
                    return points, trades, True
                _settle_options(state, position, settlement, due, trades)
                state['pending'] = None
                position = None

        pending = state.get('pending')
        if pending:
            if pending['action'] == 'enter_short' and pending['kind'] == 'spot':
                if bar['volume'] > 0:
                    _open_spot(state, config, bar, pending, trades)
                    state['pending'] = None
                else:
                    state['counts']['unfilled_zero_volume'] += 1
                    state['pending'] = None
            elif pending['action'] in {'enter_short', 'enter_long_vol'} and pending['kind'] == 'options':
                if now_ms >= int(pending['expires_ms']):
                    _finish_unfilled_option_entry(state, pending)
                    state['pending'] = None
                else:
                    leg_bars, no_fill_reason = _leg_candles(pending['legs'], now_ms, config, option_cache, db_path)
                    if leg_bars:
                        fill_signal = {**pending, 'underlying_price': signal_bar['open']}
                        if _open_options(state, config, bar, pending['legs'], leg_bars,
                                         _d(bar['open']), fill_signal, trades):
                            state['pending'] = None
                        else:
                            state['pending'] = None
                    elif no_fill_reason == 'zero_volume':
                        pending['saw_zero_volume'] = True
                    else:
                        pending['had_unknown_data'] = True
                        state['metrics_valid'] = False
                        _append_warning(state, 'option_entry_trade_data_unavailable_or_missing')
            elif pending['action'] == 'exit_short' and state.get('position'):
                position = state['position']
                if position['kind'] == 'spot' and bar['volume'] > 0:
                    price = _slipped(_d(bar['open']), 1, config['slippage_bps'])
                    _close_spot(state, bar, price, pending.get('reason') or 'strategy_exit', config, trades)
                    state['pending'] = None
                elif position['kind'] == 'options':
                    leg_bars, no_fill_reason = _leg_candles(position['legs'], now_ms, config, option_cache, db_path)
                    if leg_bars:
                        _close_options(state, config, bar, leg_bars, pending.get('reason') or 'strategy_exit', spot, trades)
                        state['pending'] = None
                    else:
                        if no_fill_reason != 'zero_volume':
                            state['metrics_valid'] = False
                            _append_warning(state, 'option_exit_trade_data_unavailable_or_missing')
                        _append_warning(state, 'option_exit_waiting_positive_volume_all_legs')

        position = state.get('position')
        # Stops spot usam apenas OHLC conhecido do candle atual; stop vem primeiro
        # se stop e alvo aparecem no mesmo candle. Execução é aproximada por candle.
        if position and position['kind'] == 'spot':
            position['bars_held'] += 1
            stop = _d(position['stop_price'])
            target = _d(position['target_price']) if position.get('target_price') else None
            hit_stop = _d(bar['high']) >= stop
            hit_target = target is not None and _d(bar['low']) <= target
            if hit_stop and bar['volume'] > 0:
                price = max(_d(bar['open']), stop)
                _close_spot(state, bar, _slipped(price, 1, config['slippage_bps']), 'stop_intrabar_conservative', config, trades)
                state['pending'] = None
            elif hit_target and bar['volume'] > 0:
                _close_spot(state, bar, _slipped(target, 1, config['slippage_bps']), 'target_intrabar', config, trades)
                state['pending'] = None
            elif (hit_stop or hit_target) and not state.get('pending'):
                state['pending'] = {'kind': 'spot', 'action': 'exit_short',
                                    'reason': 'stop_waiting_positive_volume' if hit_stop else 'target_waiting_positive_volume'}
        elif position and position['kind'] == 'options':
            position['bars_held'] += 1

        position = state.get('position')
        if position and position['kind'] == 'options':
            for leg in position['legs']:
                month, unavailable = _ensure_option_month(leg['instrument_name'], now_ms,
                                                          int(leg['expiration_ms']), config, option_cache, db_path)
                option_bar = month.get(now_ms)
                if option_bar and option_bar['volume'] > 0:
                    state['last_marks'][leg['instrument_name']] = {
                        'price': _s(_d(option_bar['close'])), 'time_ms': now_ms}
                elif unavailable:
                    state['metrics_valid'] = False
                    _append_warning(state, 'option_mark_trade_data_unavailable_or_missing')
        if position and position['kind'] == 'spot' and config['spot_model'] == 'theoretical_short':
            borrow = (_d(position['qty_btc']) * spot * _d(config['short_borrow_bps_daily'])
                      / Decimal(10_000) * _d(step_ms) / Decimal(86_400_000))
            state['cash_quote'] = _s(_d(state['cash_quote']) - borrow)
            state['borrow_cost_quote'] = _s(_d(state['borrow_cost_quote']) + borrow)

        history = state['history']
        signal_input = history + [signal_bar]
        index = len(signal_input) - 1
        signal_state: dict[str, Any] = {'position_open': bool(state.get('position'))}
        if state.get('position'):
            pos = state['position']
            signal_state['entry_price'] = float(pos.get('underlying_entry') or pos.get('entry_price'))
            signal_state['bars_held'] = pos.get('bars_held', 0)
            if pos.get('target_price'):
                signal_state['target_price'] = float(pos['target_price'])
        signal = strategy_signal(config['strategy_id'], signal_input, index, config['params'], signal_state)
        if signal.action:
            state['counts']['signals'] += 1
            if signal.action in {'enter_short', 'enter_long_vol'} and not state.get('position') and not state.get('pending'):
                if config['asset'] == 'spot':
                    if signal.action != 'enter_short':
                        raise ValueError('A estratégia selecionada não é compatível com spot.')
                    target = signal.target_price
                    state['pending'] = {'kind': 'spot', 'action': 'enter_short', 'reason': signal.reason,
                                        'stop_distance': signal.stop_distance,
                                        'target_price': target, 'reward_risk': config['params'].get('reward_risk')}
                else:
                    fill_ms = now_ms + step_ms
                    legs = _select_option_legs(config, universe, metadata_cache, float(signal_bar['close']),
                                               now_ms + step_ms, fill_ms)
                    if legs:
                        state['pending'] = {'kind': 'options', 'action': signal.action, 'reason': signal.reason,
                                            'legs': legs, 'stop_distance': signal.stop_distance,
                                            'target_price': signal.target_price,
                                            'reward_risk': config['params'].get('reward_risk'),
                                            'factor_score': signal.factor_score,
                                            'factor_values': dict(signal.factor_values),
                                            'expires_ms': min(int(leg['expiration_ms']) for leg in legs),
                                            'saw_zero_volume': False, 'had_unknown_data': False}
                    else:
                        state['counts']['rejected_contract'] += 1
                        _append_warning(state, 'no_historical_contract_set_available_at_signal')
            elif signal.action in {'exit_short', 'exit_long_vol'} and state.get('position') and not state.get('pending'):
                state['pending'] = {'kind': state['position']['kind'], 'action': 'exit_short',
                                    'reason': signal.reason}

        quote_equity, btc_equity, risk_status = _equity(state, spot, config, now_ms)
        if quote_equity is not None:
            point = {'seq': state['seq'], 'time_ms': now_ms, 'spot': float(spot),
                     'equity_quote': float(quote_equity), 'equity_btc': float(btc_equity),
                     'detail': {'risk_status': risk_status, 'position_open': bool(state.get('position'))}}
        else:
            point = {'seq': state['seq'], 'time_ms': now_ms, 'spot': float(spot),
                     'equity_quote': None, 'equity_btc': None,
                     'detail': {'risk_status': risk_status, 'position_open': bool(state.get('position'))}}
        points.append(point)
        state['seq'] += 1
        state['history'] = (signal_input[-max_history:])
        state['cursor_ms'] = now_ms
        # Preserve an exact pre-candle checkpoint if official expiry data is absent.
        if state.get('error'):
            state.clear(); state.update(safe_state)
            state['error'] = f'Preço oficial de liquidação Deribit indisponível para uma posição vencida.'
            return points[:-1], trades, True
    return points, trades, stopped


def _metrics(state: dict[str, Any], config: dict[str, Any], points: list[dict[str, Any]],
             trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [trade for trade in trades if trade['status'] in {'closed', 'settled'}]
    pnl = [float(trade.get('pnl_quote') or 0) for trade in closed]
    # Zero closed trades means realized P&L is known to be zero. Open trades
    # affect total return, but do not make the already-realized amount unknown.
    realized_pnl_available = all(trade.get('pnl_quote') is not None for trade in closed)
    initial_equity = float(_d(state['initial_equity_quote'])) if state['initial_equity_quote'] is not None else None
    realized_pnl = sum(pnl) if realized_pnl_available else None
    realized_pnl_return = (realized_pnl / initial_equity * 100
                           if realized_pnl is not None and math.isfinite(realized_pnl)
                           and initial_equity is not None and math.isfinite(initial_equity)
                           and initial_equity > 0 else None)
    # Retorno depende dos extremos, drawdown da trajetória inteira. Uma marca
    # antiga nunca substitui a avaliação final de uma posição ainda aberta.
    final_equity = points[-1]['equity_quote'] if points else None
    total_return = (final_equity / initial_equity - 1) if initial_equity not in (None, 0) and final_equity is not None else None
    execution_unknown = any(warning in state['warnings'] for warning in (
        'option_entry_trade_data_unavailable_or_missing', 'option_exit_trade_data_unavailable_or_missing'))
    return_available = total_return is not None and not execution_unknown
    drawdown_available = state['metrics_valid'] and return_available
    wins = sum(value > 0 for value in pnl)
    factor_scores = [float(trade['factor_score']) for trade in closed
                     if isinstance(trade.get('factor_score'), (int, float))
                     and math.isfinite(float(trade['factor_score']))]
    return {'total_return_pct': total_return * 100 if return_available else None,
            'initial_equity_quote': initial_equity,
            'realized_pnl_return_pct': realized_pnl_return,
            'max_drawdown_pct': float(_d(state['max_drawdown']) * 100) if drawdown_available else None,
            'closed_trades': len(closed), 'open_trades': sum(trade['status'] == 'open' for trade in trades),
            'win_rate_pct': wins / len(closed) * 100 if closed else None,
            'mean_entry_factor_score': sum(factor_scores) / len(factor_scores) if factor_scores else None,
            'net_pnl_quote': final_equity - initial_equity if return_available else None,
            'realized_pnl_quote': realized_pnl,
            'realized_pnl_available': realized_pnl_available,
            'fees_btc': float(_d(state['fees_btc'])), 'fees_quote': float(_d(state['fees_quote'])),
            'borrow_cost_quote': float(_d(state['borrow_cost_quote'])),
            'coverage': 'incomplete' if state['warnings'] else 'observed',
            'metrics_available': return_available and drawdown_available,
            'return_available': return_available, 'drawdown_available': drawdown_available,
            'warnings': list(state['warnings']),
            'counts': dict(state['counts']), 'native_balance_btc': float(_d(state['cash_btc'])),
            'native_balance_quote': float(_d(state['cash_quote'])),
            'risk_status': state['risk_status'], 'strategy_id': config['strategy_id'],
            'asset': config['asset'], 'resolution': config['resolution']}


class BacktestWorker:
    def __init__(self, db_path: str | None = None, *, poll_seconds: float = 1.0):
        self.db_path = db_path
        self.poll_seconds = poll_seconds
        self.owner = f'optimo-{uuid.uuid4()}'
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._generation: int | None = None
        self._metadata_cache: dict[str, dict[str, Any]] = {}

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        store.initialize(self.db_path)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name='optimo-backtest-worker', daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout)

    def wake(self) -> None:
        # Poll interval stays short so the worker can honor pause and cancellation.
        return None

    @contextmanager
    def _lease_heartbeat(self, generation: int) -> Iterator[None]:
        done = threading.Event()

        def renew() -> None:
            while not done.wait(10):
                if self._stop.is_set():
                    return
                try:
                    if not store.heartbeat_lease(self.owner, generation, path=self.db_path):
                        return
                except Exception:
                    # A verificação de fencing continua obrigatória em cada gravação.
                    return

        thread = threading.Thread(target=renew, name='optimo-backtest-heartbeat', daemon=True)
        thread.start()
        try:
            yield
        finally:
            done.set()
            thread.join(timeout=1)

    def _loop(self) -> None:
        while not self._stop.is_set():
            generation = store.acquire_lease(self.owner, path=self.db_path)
            if generation is None:
                self._stop.wait(self.poll_seconds)
                continue
            self._generation = generation
            store.recover_runs(generation, path=self.db_path)
            run = store.claim_next(self.owner, generation, path=self.db_path)
            if run is None:
                store.heartbeat_lease(self.owner, generation, path=self.db_path)
                self._stop.wait(self.poll_seconds)
                continue
            try:
                with self._lease_heartbeat(generation):
                    self._process(run, generation)
            except Exception as exc:
                current = store.get_run(run['id'], self.db_path)
                if current and current['status'] in {'running', 'checking'}:
                    checkpoint = current['checkpoint'] or _new_checkpoint(current['config'])
                    result = {'metrics_available': False, 'coverage': 'incomplete',
                              'error': str(exc), 'warnings': checkpoint.get('warnings', [])}
                    try:
                        store.save_checkpoint(run['id'], self.owner, generation, status='failed',
                            progress=current['progress'], cursor_ms=current['cursor_ms'],
                            checkpoint=checkpoint, points=[], trades=[], result=result,
                            error=str(exc), path=self.db_path)
                    except Exception:
                        pass
            finally:
                store.heartbeat_lease(self.owner, generation, path=self.db_path)
        if self._generation is not None:
            store.release_lease(self.owner, self._generation, path=self.db_path)

    def _load_universe(self, state: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            return data.option_universe()
        except Exception as exc:
            local = data.local_option_universe()
            if local:
                _append_warning(state, 'current_deribit_catalog_unavailable_local_catalog_only')
                return local
            raise data.DataUnavailable(f'Catálogo histórico de opções indisponível: {exc}') from exc

    def _process(self, run: dict[str, Any], generation: int) -> None:
        config = run['config']
        state = run['checkpoint'] if run['checkpoint'] else _new_checkpoint(config)
        default_counts = _new_checkpoint(config)['counts']
        counts = state.setdefault('counts', {})
        for key, value in default_counts.items():
            counts.setdefault(key, value)
        state.setdefault('warnings', [])
        state.setdefault('last_marks', {})
        universe: list[dict[str, Any]] = []
        if config['asset'] == 'options':
            universe = self._load_universe(state)
            if not universe:
                raise data.DataUnavailable('Nenhum contrato histórico de opções foi encontrado.')
            _append_warning(state, 'catalog_completeness_depends_on_local_and_public_deribit_records')
            if any(item.get('catalog_incomplete') for item in universe):
                _append_warning(state, 'one_or_more_deribit_option_catalog_queries_failed')
            _append_warning(state, 'margin_uses_btc_usdc_spot_proxy_and_does_not_reproduce_historical_liquidation')
        option_cache: dict[tuple[str, int, int], tuple[dict[int, dict[str, Any]], bool]] = {}
        start = config['start_ms']
        test_start = start
        end = config['end_ms']
        step_ms = RESOLUTIONS[config['resolution']][1] * 1000
        cursor = state.get('cursor_ms')
        reference_market = config.get('reference_market', 'spot')
        signal_market = 'perpetual' if config['asset'] == 'options' and reference_market == 'perpetual' else 'spot'
        signal_instrument = 'BTC-PERPETUAL' if signal_market == 'perpetual' else data.SPOT_INSTRUMENT
        while start < end:
            current_month_start, current_month_end = _month_bounds(start)
            block_start = max(start, ceil_interval(current_month_start, config['resolution']))
            block_end = min(end, ceil_interval(current_month_end, config['resolution']))
            if block_end <= block_start:
                start = max(start + step_ms, block_end)
                continue
            for page_start, page_end, signal_page in data.iter_candle_pages(signal_market, signal_instrument,
                                                                       config['resolution'], block_start, block_end,
                                                                       db_path=self.db_path):
                if signal_page['status'] != 'ok':
                    raise data.DataUnavailable(f'Série de referência {signal_market} indisponível em {page_start}–{page_end}.')
                reference_bars = None
                bars = signal_page['candles']
                if signal_market == 'perpetual':
                    spot_page_iter = data.iter_candle_pages('spot', data.SPOT_INSTRUMENT,
                                                            config['resolution'], page_start, page_end,
                                                            db_path=self.db_path)
                    try:
                        spot_page_start, spot_page_end, spot_page = next(spot_page_iter)
                    except StopIteration as exc:
                        raise data.DataUnavailable('Série BTC_USDC ausente para conversão do backtest de opções.') from exc
                    if (spot_page_start != page_start or spot_page_end != page_end
                            or spot_page['status'] != 'ok'):
                        raise data.DataUnavailable(f'Série BTC_USDC desalinhada em {page_start}–{page_end}.')
                    reference_bars = signal_page['candles']
                    bars = spot_page['candles']
                    if [item['time'] for item in bars] != [item['time'] for item in reference_bars]:
                        raise data.DataUnavailable(f'Séries BTC_USDC e BTC-PERPETUAL desalinhadas em {page_start}–{page_end}.')
                if cursor is not None:
                    bars = [bar for bar in bars if bar['time'] * 1000 > cursor]
                if bars:
                    points, trades, pending_settlement = _process_page(
                        run, config, bars, state, universe, self._metadata_cache,
                        option_cache, self.db_path, reference_bars=reference_bars)
                    if pending_settlement:
                        reason = state.pop('error', 'Preço oficial de liquidação indisponível.')
                        progress = max(0, min(1, (state['cursor_ms'] - test_start + step_ms) / (end - test_start))) if state.get('cursor_ms') is not None else 0
                        store.save_checkpoint(run['id'], self.owner, generation, status='paused',
                            progress=progress, cursor_ms=state.get('cursor_ms'), checkpoint=state,
                            points=points, trades=trades, error=reason, path=self.db_path)
                        return
                    cursor = state['cursor_ms']
                    progress = max(0, min(1, (cursor - test_start + step_ms) / (end - test_start)))
                    current = store.get_run(run['id'], self.db_path)
                    if not current:
                        return
                    if current['control'] == 'cancel':
                        store.save_checkpoint(run['id'], self.owner, generation, status='cancelled',
                            progress=progress, cursor_ms=cursor, checkpoint=state,
                            points=points, trades=trades, path=self.db_path)
                        return
                    if current['control'] == 'pause':
                        store.save_checkpoint(run['id'], self.owner, generation, status='paused',
                            progress=progress, cursor_ms=cursor, checkpoint=state,
                            points=points, trades=trades, path=self.db_path)
                        return
                    store.save_checkpoint(run['id'], self.owner, generation, status='running',
                        progress=progress, cursor_ms=cursor, checkpoint=state,
                        points=points, trades=trades, path=self.db_path)
                    if not store.heartbeat_lease(self.owner, generation, path=self.db_path):
                        return
            start = block_end
        pending = state.get('pending')
        if pending and pending.get('action') in {'enter_short', 'enter_long_vol'}:
            if pending.get('kind') == 'options':
                _finish_unfilled_option_entry(state, pending, end_of_test=True)
            else:
                state['counts']['unfilled_end_of_test'] += 1
                _append_warning(state, 'pending_entry_not_executed_before_end_of_test')
            state['pending'] = None
        # Do not fabricate an exit at the requested end. Preserve open positions and mark them.
        result_rows = store.results(run['id'], self.db_path) or {'points': [], 'trades': []}
        result = _metrics(state, config, result_rows['points'], result_rows['trades'])
        if result['realized_pnl_return_pct'] is None:
            raise RuntimeError('O backtest não pode ser concluído sem capital inicial e P&L realizado calculáveis.')
        store.save_checkpoint(run['id'], self.owner, generation, status='completed', progress=1,
            cursor_ms=state.get('cursor_ms'), checkpoint=state, points=[], trades=[],
            result=result, path=self.db_path)
