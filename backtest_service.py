"""Contrato de configuração e catálogo público do backtest."""
from __future__ import annotations

import math
from typing import Any

from backtest_engine import OPTION_STRUCTURES, RESOLUTIONS, STRATEGIES, validate_strategy


CONFIG_VERSION = 1


def _number(value: Any, name: str, low: float, high: float, *, integer: bool = False) -> float | int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f'{name}: informe um número finito.')
    if not low <= value <= high:
        raise ValueError(f'{name}: valor fora do intervalo permitido.')
    if integer and int(value) != value:
        raise ValueError(f'{name}: informe um inteiro.')
    return int(value) if integer else float(value)


def normalize_config(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError('Configuração do backtest inválida.')
    allowed = {'version', 'asset', 'resolution', 'start_ms', 'end_ms', 'strategy_id', 'params',
               'spot_model', 'initial_quote', 'initial_btc', 'position_size_pct',
               'option_structure', 'settlement_currency', 'contracts', 'target_dte_days',
               'min_dte_days', 'max_dte_days', 'moneyness_adjustment_pct',
               'fee_rate_pct', 'slippage_bps',
               'short_borrow_bps_daily', 'max_mark_age_minutes'}
    extra = set(raw) - allowed
    if extra:
        raise ValueError('Campo desconhecido: ' + ', '.join(sorted(extra)))
    version = raw.get('version', CONFIG_VERSION)
    if version != CONFIG_VERSION:
        raise ValueError('Versão de configuração do backtest não suportada.')
    asset = raw.get('asset')
    if asset not in {'spot', 'options'}:
        raise ValueError('Mercado precisa ser spot ou opções.')
    resolution = raw.get('resolution', '15M')
    if resolution not in RESOLUTIONS:
        raise ValueError('Timeframe de backtest inválido.')
    start_ms = _number(raw.get('start_ms'), 'Data inicial', 0, 253402300799000, integer=True)
    end_ms = _number(raw.get('end_ms'), 'Data final', 1, 253402300799000, integer=True)
    step_ms = RESOLUTIONS[resolution][1] * 1000
    if end_ms <= start_ms or start_ms % step_ms or end_ms % step_ms:
        raise ValueError('As datas devem formar um intervalo crescente alinhado ao timeframe UTC.')
    if (end_ms - start_ms) // step_ms > 1_000_000:
        raise ValueError('O intervalo excede o limite de candles por backtest.')
    strategy_id = raw.get('strategy_id')
    params = validate_strategy(strategy_id, raw.get('params'))
    model = raw.get('spot_model', 'inventory')
    if model not in {'inventory', 'theoretical_short'}:
        raise ValueError('Modelo de operação spot inválido.')
    initial_quote = _number(raw.get('initial_quote', 10000), 'Saldo inicial em USDC', 0, 1e12)
    initial_btc = _number(raw.get('initial_btc', 1), 'Saldo inicial em BTC', 0, 1e9)
    if initial_quote == 0 and initial_btc == 0:
        raise ValueError('O capital inicial precisa ser maior que zero.')
    position_size_pct = _number(raw.get('position_size_pct', 10), 'Tamanho por operação (%)', 0.1, 100)
    option_structure = raw.get('option_structure')
    settlement = raw.get('settlement_currency', 'BTC')
    contracts = _number(raw.get('contracts', 1), 'Contratos-base por perna', 1, 100000, integer=True)
    target_dte = _number(raw.get('target_dte_days', 30), 'Vencimento-alvo em dias', 1, 365, integer=True)
    min_dte = _number(raw.get('min_dte_days', 7), 'DTE mínimo', 1, 365, integer=True)
    max_dte = _number(raw.get('max_dte_days', 90), 'DTE máximo', 1, 730, integer=True)
    if asset == 'options':
        if option_structure not in OPTION_STRUCTURES:
            raise ValueError('Selecione uma estrutura de opções válida.')
        if settlement not in {'BTC', 'USDC'}:
            raise ValueError('Moeda de liquidação precisa ser BTC ou USDC.')
        if min_dte > target_dte or target_dte > max_dte:
            raise ValueError('Vencimento-alvo precisa estar entre DTE mínimo e máximo.')
    else:
        option_structure = None
        settlement = None
    return {
        'version': CONFIG_VERSION, 'asset': asset, 'resolution': resolution,
        'start_ms': int(start_ms), 'end_ms': int(end_ms), 'strategy_id': strategy_id,
        'params': params, 'spot_model': model, 'initial_quote': initial_quote,
        'initial_btc': initial_btc, 'position_size_pct': position_size_pct,
        'option_structure': option_structure, 'settlement_currency': settlement,
        'contracts': int(contracts), 'target_dte_days': int(target_dte),
        'min_dte_days': int(min_dte), 'max_dte_days': int(max_dte),
        'moneyness_adjustment_pct': _number(raw.get('moneyness_adjustment_pct', 0),
                                            'Ajuste de moneyness (%)', -20, 20),
        'fee_rate_pct': _number(raw.get('fee_rate_pct', 0), 'Taxa por prêmio (%)', 0, 10),
        'slippage_bps': _number(raw.get('slippage_bps', 0), 'Slippage (bps)', 0, 1000),
        'short_borrow_bps_daily': _number(raw.get('short_borrow_bps_daily', 0), 'Custo diário do BTC vendido (%)', 0, 1000),
        'max_mark_age_minutes': _number(raw.get('max_mark_age_minutes', 60), 'Idade máxima de marcação (min)', 1, 1440, integer=True),
    }


def catalog() -> dict[str, Any]:
    return {
        'version': CONFIG_VERSION,
        'resolutions': [{'id': key, 'label': key, 'seconds': value[1]} for key, value in RESOLUTIONS.items()],
        'strategies': [{'id': key, 'name': value['name'], 'description': value['description'],
                        'params': value['params']} for key, value in STRATEGIES.items()],
        'option_structures': [{'id': key, 'name': value['name'], 'legs': value['legs']}
                              for key, value in OPTION_STRUCTURES.items()],
        'defaults': {'resolution': '15M', 'spot_model': 'inventory', 'initial_quote': 10000,
                     'initial_btc': 1, 'position_size_pct': 10, 'settlement_currency': 'BTC',
                     'contracts': 1, 'target_dte_days': 30, 'min_dte_days': 7,
                     'max_dte_days': 90, 'moneyness_adjustment_pct': 0,
                     'fee_rate_pct': 0, 'slippage_bps': 0,
                     'short_borrow_bps_daily': 0, 'max_mark_age_minutes': 60},
        'execution': {'rule': 'Sinal após candle fechado; execução na abertura do próximo candle com volume estritamente positivo.',
                      'zero_volume': 'Nenhuma execução é registrada.',
                      'option_multileg': 'Opções: aguarda o primeiro candle posterior ao sinal com volume positivo em todas as pernas; a estrutura executa inteira ou não executa.',
                      'fee_default': '0: taxa precisa ser configurada para refletir o perfil da conta.',
                      'slippage_default': '0 bps: ajuste conforme cenário desejado.'},
    }
