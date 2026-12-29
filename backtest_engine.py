"""Regras determinísticas, sem rede, para sinais do backtest BTC.

Os sinais usam apenas candles fechados até o índice recebido. Execução e
persistência pertencem ao worker; este módulo não consulta relógio nem API.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any


RESOLUTIONS = {
    '1M': (1, 60), '3M': (3, 180), '5M': (5, 300), '10M': (10, 600),
    '15M': (15, 900), '30M': (30, 1800), '1H': (60, 3600),
}


def _field(key: str, label: str, kind: str, default: Any, minimum: float,
           maximum: float, step: float, help_text: str) -> dict[str, Any]:
    return {'key': key, 'label': label, 'type': kind, 'default': default,
            'min': minimum, 'max': maximum, 'step': step, 'help': help_text}


STRATEGIES: dict[str, dict[str, Any]] = {
    'support_breakout': {
        'name': 'Rompimento de suporte', 'description': 'Fecha abaixo da mínima anterior da janela.',
        'params': [
            _field('window', 'Janela do suporte (candles)', 'integer', 20, 3, 500, 1, 'Compara com candles anteriores; o candle do sinal fica fora da janela.'),
            _field('volume_filter', 'Exigir volume acima da média', 'boolean', False, 0, 1, 1, 'Compara o volume do sinal com a média dos candles anteriores.'),
            _field('volume_multiple', 'Volume mínimo × média', 'number', 1.0, 0.1, 10, 0.1, 'Só se aplica quando o filtro de volume está ativo.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Usado para o stop inicial.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir do preço de entrada.'),
            _field('reward_risk', 'Alvo em múltiplos do risco', 'number', 2.0, 0.2, 20, 0.1, 'Alvo de saída calculado pelo risco inicial.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 96, 1, 10000, 1, 'Saída temporal, executada no próximo candle elegível.'),
        ],
    },
    'downtrend_ma': {
        'name': 'Preço abaixo de média descendente', 'description': 'Tendência abaixo da média e rompimento de mínima recente.',
        'params': [
            _field('ma_period', 'Período da média', 'integer', 50, 3, 1000, 1, 'Média móvel simples de fechamento.'),
            _field('slope_period', 'Janela da inclinação', 'integer', 10, 1, 500, 1, 'A média atual precisa estar abaixo da média de N candles atrás.'),
            _field('breakout_window', 'Janela do rompimento', 'integer', 5, 2, 500, 1, 'Mínima dos candles anteriores ao candle do sinal.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Usado para stop.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir do preço de entrada.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 96, 1, 10000, 1, 'Saída temporal.'),
        ],
    },
    'ma_cross': {
        'name': 'Cruzamento de médias', 'description': 'Média rápida cruza abaixo da média lenta; evita repetir o sinal enquanto a posição está aberta.',
        'params': [
            _field('fast_period', 'Média rápida', 'integer', 20, 2, 500, 1, 'Média móvel simples.'),
            _field('slow_period', 'Média lenta', 'integer', 50, 3, 1000, 1, 'Precisa ser maior que a média rápida.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Usado para stop.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir da entrada.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 96, 1, 10000, 1, 'Saída temporal.'),
        ],
    },
    'failed_pullback': {
        'name': 'Pullback fracassado', 'description': 'Tendência de baixa, retorno à média e perda da mínima curta.',
        'params': [
            _field('ma_period', 'Período da média de tendência', 'integer', 50, 3, 1000, 1, 'Média móvel simples descendente.'),
            _field('slope_period', 'Janela da inclinação', 'integer', 10, 1, 500, 1, 'Confirma inclinação negativa da média.'),
            _field('pullback_window', 'Janela para detectar pullback', 'integer', 12, 3, 500, 1, 'A máxima da janela precisa alcançar a zona da média.'),
            _field('tolerance_atr', 'Tolerância da média × ATR', 'number', 0.5, 0, 5, 0.1, 'Permite aproximação da média sem exigir toque exato.'),
            _field('breakout_window', 'Janela de rompimento após pullback', 'integer', 3, 2, 100, 1, 'Fecha abaixo da mínima anterior.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Usado para zona e stop.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir da entrada.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 96, 1, 10000, 1, 'Saída temporal.'),
        ],
    },
    'bearish_momentum': {
        'name': 'Momentum baixista', 'description': 'RSI fraco junto com perda de mínima; RSI isolado nunca abre posição.',
        'params': [
            _field('rsi_period', 'Período RSI', 'integer', 14, 2, 200, 1, 'RSI de Wilder pelo fechamento.'),
            _field('rsi_max', 'RSI máximo para entrada', 'number', 45, 5, 60, 1, 'Exige RSI abaixo ou igual ao limite.'),
            _field('momentum_window', 'Janela da mínima', 'integer', 10, 2, 500, 1, 'Exige fechamento abaixo da mínima anterior.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Usado para stop.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir da entrada.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 48, 1, 10000, 1, 'Saída temporal.'),
        ],
    },
    'consolidation_breakdown': {
        'name': 'Rompimento de consolidação', 'description': 'Faixa anterior estreita seguida de fechamento abaixo do limite inferior.',
        'params': [
            _field('range_window', 'Janela da faixa', 'integer', 24, 4, 1000, 1, 'Candles que definem a faixa antes do sinal.'),
            _field('atr_period', 'Período ATR', 'integer', 14, 2, 200, 1, 'Mede a largura relativa da faixa e o stop.'),
            _field('max_range_atr', 'Largura máxima × ATR', 'number', 4.0, 0.5, 30, 0.1, 'Faixa precisa ser menor que este múltiplo do ATR.'),
            _field('breakout_buffer_atr', 'Margem de rompimento × ATR', 'number', 0, 0, 5, 0.1, 'Exige fechamento abaixo do suporte por esta margem.'),
            _field('stop_atr', 'Stop × ATR', 'number', 2.0, 0.2, 20, 0.1, 'Distância do stop a partir da entrada.'),
            _field('target_range_multiple', 'Alvo × altura da faixa', 'number', 1.5, 0.2, 20, 0.1, 'Alvo medido a partir do suporte rompido.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 96, 1, 10000, 1, 'Saída temporal.'),
        ],
    },
}


OPTION_STRUCTURES: dict[str, dict[str, Any]] = {
    'long_put': {'name': 'Put comprada', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}]},
    'bear_put_spread': {'name': 'Bear put spread', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}, {'side': 'put', 'position': -1, 'moneyness_pct': -5}]},
    'bear_call_spread': {'name': 'Bear call spread', 'legs': [{'side': 'call', 'position': -1, 'moneyness_pct': 2}, {'side': 'call', 'position': 1, 'moneyness_pct': 7}]},
    'put_ratio': {'name': 'Put ratio (risco de cauda)', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}, {'side': 'put', 'position': -2, 'moneyness_pct': -5}]},
    'put_backspread': {'name': 'Put backspread', 'legs': [{'side': 'put', 'position': -1, 'moneyness_pct': 0}, {'side': 'put', 'position': 2, 'moneyness_pct': -5}]},
    'protected_risk_reversal': {'name': 'Risk reversal protegido', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}, {'side': 'call', 'position': -1, 'moneyness_pct': 3}, {'side': 'call', 'position': 1, 'moneyness_pct': 8}]},
}


def config_defaults() -> dict[str, Any]:
    return {key: field['default'] for key, spec in STRATEGIES.items()
            for field in spec['params']}


def validate_strategy(strategy_id: str, params: dict[str, Any] | None) -> dict[str, Any]:
    if strategy_id not in STRATEGIES:
        raise ValueError('Estratégia desconhecida.')
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise ValueError('Parâmetros da estratégia inválidos.')
    fields = {field['key']: field for field in STRATEGIES[strategy_id]['params']}
    extra = set(params) - set(fields)
    if extra:
        raise ValueError('Parâmetro desconhecido: ' + ', '.join(sorted(extra)))
    normalized = {}
    for key, field in fields.items():
        value = params.get(key, field['default'])
        if field['type'] == 'boolean':
            if type(value) is not bool:
                raise ValueError(f'{field["label"]}: valor booleano inválido.')
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f'{field["label"]}: valor numérico inválido.')
            if value < field['min'] or value > field['max']:
                raise ValueError(f'{field["label"]}: valor fora do intervalo permitido.')
            if field['type'] == 'integer' and int(value) != value:
                raise ValueError(f'{field["label"]}: use um número inteiro.')
        normalized[key] = value
    if strategy_id == 'ma_cross' and normalized['fast_period'] >= normalized['slow_period']:
        raise ValueError('A média rápida precisa ser menor que a média lenta.')
    return normalized


def validate_candle(candle: dict[str, Any]) -> dict[str, float | int]:
    if not isinstance(candle, dict) or type(candle.get('time')) is not int:
        raise ValueError('Candle sem timestamp inteiro.')
    result: dict[str, float | int] = {'time': candle['time']}
    for key in ('open', 'high', 'low', 'close'):
        value = candle.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError(f'Candle com {key} inválido.')
        result[key] = float(value)
    if not result['low'] <= min(result['open'], result['close']) <= max(result['open'], result['close']) <= result['high']:
        raise ValueError('OHLC incoerente.')
    volume = candle.get('volume')
    if isinstance(volume, bool) or not isinstance(volume, (int, float)) or not math.isfinite(volume) or volume < 0:
        raise ValueError('Candle sem volume válido; não é possível comprovar execução.')
    result['volume'] = float(volume)
    return result


def sma(values: list[float], end: int, period: int) -> float | None:
    start = end - period + 1
    if start < 0:
        return None
    return sum(values[start:end + 1]) / period


def atr(candles: list[dict[str, Any]], end: int, period: int) -> float | None:
    if end < period:
        return None
    ranges = []
    for index in range(1, end + 1):
        previous = candles[index - 1]['close']
        bar = candles[index]
        ranges.append(max(bar['high'] - bar['low'], abs(bar['high'] - previous), abs(bar['low'] - previous)))
    value = sum(ranges[:period]) / period
    for current in ranges[period:]:
        value = (value * (period - 1) + current) / period
    return value


def rsi(values: list[float], end: int, period: int) -> float | None:
    if end < period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, end + 1)]
    gains = sum(max(change, 0.0) for change in changes[:period]) / period
    losses = sum(max(-change, 0.0) for change in changes[:period]) / period
    for change in changes[period:]:
        gains = (gains * (period - 1) + max(change, 0.0)) / period
        losses = (losses * (period - 1) + max(-change, 0.0)) / period
    if gains == 0 and losses == 0:
        return 50.0
    if losses == 0:
        return 100.0
    return 100 - 100 / (1 + gains / losses)


@dataclass(frozen=True)
class Signal:
    action: str | None
    stop_distance: float | None = None
    target_price: float | None = None
    reason: str | None = None


def strategy_signal(strategy_id: str, candles: list[dict[str, Any]], index: int,
                    params: dict[str, Any], state: dict[str, Any]) -> Signal:
    """Avalia somente o candle fechado em `index` e o histórico anterior."""
    if strategy_id not in STRATEGIES or not 0 <= index < len(candles):
        raise ValueError('Índice ou estratégia inválidos.')
    p = validate_strategy(strategy_id, params)
    history = candles[:index + 1]
    closes = [bar['close'] for bar in history]
    current = history[index]
    previous = history[index - 1] if index else None
    if state.get('position_open') and state.get('bars_held', 0) >= p.get('max_holding_bars', 10**9):
        return Signal('exit_short', reason='maximum_holding_time')
    atr_value = atr(history, index, p.get('atr_period', 14))
    if atr_value is None:
        return Signal(None)
    action = None
    stop_distance = p.get('stop_atr', 2.0) * atr_value
    target_price = None
    reason = None

    if strategy_id == 'support_breakout':
        window = p['window']
        if index < window:
            return Signal(None)
        support = min(bar['low'] for bar in history[index - window:index])
        mean_volume = sum(bar['volume'] for bar in history[index - window:index]) / window
        crossed = previous is not None and previous['close'] >= support and current['close'] < support
        if crossed and (not p['volume_filter'] or current['volume'] >= mean_volume * p['volume_multiple']):
            action, reason = 'enter_short', 'close_below_previous_support'
        if state.get('entry_price') and current['close'] >= state['entry_price'] + stop_distance:
            action, reason = 'exit_short', 'atr_stop_close'
        elif state.get('entry_price') and current['close'] <= state['entry_price'] - stop_distance * p['reward_risk']:
            action, reason = 'exit_short', 'reward_risk_target_close'
    elif strategy_id == 'downtrend_ma':
        period, slope = p['ma_period'], p['slope_period']
        average = sma(closes, index, period)
        old_average = sma(closes, index - slope, period) if index >= slope else None
        window = p['breakout_window']
        if average is None or old_average is None or index < window:
            return Signal(None)
        support = min(bar['low'] for bar in history[index - window:index])
        crossed = previous is not None and previous['close'] >= support and current['close'] < support
        if current['close'] < average and average < old_average and crossed:
            action, reason = 'enter_short', 'downtrend_and_low_break'
        if state.get('entry_price') and current['close'] >= state['entry_price'] + stop_distance:
            action, reason = 'exit_short', 'atr_stop_close'
        elif state.get('entry_price') and current['close'] > average:
            action, reason = 'exit_short', 'reclaim_ma_close'
    elif strategy_id == 'ma_cross':
        fast, slow = p['fast_period'], p['slow_period']
        fast_now, slow_now = sma(closes, index, fast), sma(closes, index, slow)
        fast_prev, slow_prev = (sma(closes, index - 1, fast), sma(closes, index - 1, slow)) if index else (None, None)
        if None in (fast_now, slow_now, fast_prev, slow_prev):
            return Signal(None)
        if fast_prev >= slow_prev and fast_now < slow_now:
            action, reason = 'enter_short', 'bearish_ma_cross'
        elif state.get('position_open') and (fast_prev <= slow_prev and fast_now > slow_now):
            action, reason = 'exit_short', 'bullish_ma_cross'
        if state.get('entry_price') and current['close'] >= state['entry_price'] + stop_distance:
            action, reason = 'exit_short', 'atr_stop_close'
    elif strategy_id == 'failed_pullback':
        period, slope, window = p['ma_period'], p['slope_period'], p['pullback_window']
        average = sma(closes, index, period)
        old_average = sma(closes, index - slope, period) if index >= slope else None
        if average is None or old_average is None or index < max(window, p['breakout_window']):
            return Signal(None)
        recent = history[index - window:index]
        pullback = max(bar['high'] for bar in recent) >= average - atr_value * p['tolerance_atr']
        support = min(bar['low'] for bar in history[index - p['breakout_window']:index])
        crossed = previous is not None and previous['close'] >= support and current['close'] < support
        if average < old_average and current['close'] < average and pullback and crossed:
            action, reason = 'enter_short', 'failed_pullback_low_break'
        if state.get('entry_price') and (current['close'] >= average or current['close'] >= state['entry_price'] + stop_distance):
            action, reason = 'exit_short', 'pullback_invalidated_or_stop'
    elif strategy_id == 'bearish_momentum':
        momentum = p['momentum_window']
        rsi_value = rsi(closes, index, p['rsi_period'])
        if rsi_value is None or index < momentum:
            return Signal(None)
        support = min(bar['low'] for bar in history[index - momentum:index])
        crossed = previous is not None and previous['close'] >= support and current['close'] < support
        if rsi_value <= p['rsi_max'] and crossed:
            action, reason = 'enter_short', 'weak_rsi_and_low_break'
        if state.get('entry_price') and (current['close'] >= state['entry_price'] + stop_distance or rsi_value > 55):
            action, reason = 'exit_short', 'momentum_recovery_or_stop'
    elif strategy_id == 'consolidation_breakdown':
        window = p['range_window']
        if index < window:
            return Signal(None)
        prior = history[index - window:index]
        floor = min(bar['low'] for bar in prior)
        ceiling = max(bar['high'] for bar in prior)
        tight = ceiling - floor <= atr_value * p['max_range_atr']
        threshold = floor - atr_value * p['breakout_buffer_atr']
        crossed = previous is not None and previous['close'] >= threshold and current['close'] < threshold
        if tight and crossed:
            action, reason = 'enter_short', 'tight_range_breakdown'
            target_price = floor - (ceiling - floor) * p['target_range_multiple']
        if state.get('entry_price') and current['close'] >= state['entry_price'] + stop_distance:
            action, reason = 'exit_short', 'atr_stop_close'
        elif state.get('target_price') and current['close'] <= state['target_price']:
            action, reason = 'exit_short', 'range_target_close'
    return Signal(action, stop_distance if action == 'enter_short' else None, target_price, reason)

\n