"""Regras determinísticas, sem rede, para sinais do backtest BTC.

Os sinais usam apenas candles fechados até o índice recebido. Execução e
persistência pertencem ao worker; este módulo não consulta relógio nem API.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from deribit_resolutions import BACKTEST_RESOLUTIONS, DERIBIT_RESOLUTIONS, interval_seconds


RESOLUTIONS = {
    key: (DERIBIT_RESOLUTIONS[key][0], interval_seconds(key))
    for key in BACKTEST_RESOLUTIONS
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
    'volatility_expansion': {
        'name': 'Expansão de volatilidade',
        'description': 'Compra volatilidade quando retorno, amplitude e volume aceleram juntos; encerra quando o conjunto perde força.',
        'params': [
            _field('short_window', 'Janela curta (candles)', 'integer', 4, 2, 200, 1, 'Retornos e amplitudes recentes usados para detectar aceleração.'),
            _field('baseline_window', 'Janela de referência (candles)', 'integer', 48, 8, 1000, 1, 'Histórico anterior usado para comparar a atividade recente.'),
            _field('expansion_multiple', 'Expansão de volatilidade × base', 'number', 1.5, 1.05, 10, 0.05, 'Mínimo da volatilidade realizada recente sobre a janela de referência.'),
            _field('range_multiple', 'Expansão de amplitude × base', 'number', 1.25, 1.05, 10, 0.05, 'Mínimo da amplitude média recente sobre a janela de referência.'),
            _field('volume_multiple', 'Expansão de volume × base', 'number', 1.2, 1.01, 10, 0.05, 'Referência de volume para o fator de participação.'),
            _field('score_threshold', 'Escore multiplicativo mínimo', 'number', 1.0, 0.1, 2, 0.01, 'Média geométrica das forças relativas aos limiares; valores acima de 1 indicam confirmação conjunta mais forte.'),
            _field('exit_score_threshold', 'Escore de saída', 'number', 0.35, 0, 0.9, 0.01, 'Encerra a estrutura quando a confirmação conjunta cai abaixo deste nível.'),
            _field('max_holding_bars', 'Máximo de candles na posição', 'integer', 24, 1, 10000, 1, 'Limite temporal para a posição de volatilidade comprada.'),
        ],
    },
}


OPTION_STRUCTURES: dict[str, dict[str, Any]] = {
    'long_put': {'name': 'Put comprada', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}]},
    'long_straddle': {'name': 'Straddle comprado (volatilidade)', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': 0}, {'side': 'call', 'position': 1, 'moneyness_pct': 0}]},
    'long_strangle': {'name': 'Strangle comprado (volatilidade)', 'legs': [{'side': 'put', 'position': 1, 'moneyness_pct': -5}, {'side': 'call', 'position': 1, 'moneyness_pct': 5}]},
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
    factor_score: float | None = None
    factor_values: tuple[tuple[str, float], ...] = ()


def volatility_expansion_factors(candles: list[dict[str, Any]], end: int,
                                params: dict[str, Any]) -> dict[str, float] | None:
    """Causal multi-window factors for an expansion-of-volatility signal."""
    short_window = int(params['short_window'])
    baseline_window = int(params['baseline_window'])
    first_return = end - short_window - baseline_window + 1
    if first_return < 1:
        return None
    history = candles[:end + 1]
    closes = [float(bar['close']) for bar in history]
    returns = [math.log(closes[index] / closes[index - 1]) for index in range(1, len(closes))]
    short_returns = returns[-short_window:]
    baseline_returns = returns[-short_window - baseline_window:-short_window]
    if len(short_returns) != short_window or len(baseline_returns) != baseline_window:
        return None
    short_vol = math.sqrt(sum(value * value for value in short_returns) / short_window)
    baseline_vol = math.sqrt(sum(value * value for value in baseline_returns) / baseline_window)
    if baseline_vol <= 0:
        return None

    def ranges(start: int, stop: int) -> list[float]:
        result = []
        for index in range(start, stop):
            bar = history[index]
            previous_close = float(history[index - 1]['close'])
            result.append(max(float(bar['high']) - float(bar['low']),
                              abs(float(bar['high']) - previous_close),
                              abs(float(bar['low']) - previous_close)))
        return result

    short_start = end - short_window + 1
    baseline_start = short_start - baseline_window
    short_range = sum(ranges(short_start, end + 1)) / short_window
    baseline_range = sum(ranges(baseline_start, short_start)) / baseline_window
    if baseline_range <= 0:
        return None
    short_volume = sum(float(bar['volume']) for bar in history[short_start:end + 1]) / short_window
    baseline_volume = sum(float(bar['volume']) for bar in history[baseline_start:short_start]) / baseline_window
    volume_ratio = (short_volume + 1e-12) / (baseline_volume + 1e-12)
    vol_ratio = short_vol / baseline_vol
    range_ratio = short_range / baseline_range
    vol_factor = min(3.0, max(0.0, vol_ratio / float(params['expansion_multiple'])))
    range_factor = min(3.0, max(0.0, range_ratio / float(params['range_multiple'])))
    volume_factor = min(3.0, max(0.0, volume_ratio / float(params['volume_multiple'])))
    score = (vol_factor * range_factor * volume_factor) ** (1 / 3)
    return {'volatility_ratio': vol_ratio, 'range_ratio': range_ratio,
            'volume_ratio': volume_ratio, 'volatility_factor': vol_factor,
            'range_factor': range_factor, 'volume_factor': volume_factor,
            'score': score}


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
    if strategy_id == 'volatility_expansion':
        factors = volatility_expansion_factors(history, index, p)
        if factors is None:
            return Signal(None)
        score = factors['score']
        factor_values = tuple(factors.items())
        if state.get('position_open'):
            if state.get('bars_held', 0) >= p['max_holding_bars']:
                return Signal('exit_long_vol', reason='maximum_holding_time',
                              factor_score=score, factor_values=factor_values)
            if score <= p['exit_score_threshold']:
                return Signal('exit_long_vol', reason='volatility_expansion_faded',
                              factor_score=score, factor_values=factor_values)
            return Signal(None, factor_score=score, factor_values=factor_values)
        threshold_count = sum((factors['volatility_ratio'] >= p['expansion_multiple'],
                               factors['range_ratio'] >= p['range_multiple'],
                               factors['volume_ratio'] >= p['volume_multiple']))
        if threshold_count == 3 and score >= p['score_threshold']:
            return Signal('enter_long_vol', reason='volatility_range_volume_expansion',
                          factor_score=score, factor_values=factor_values)
        return Signal(None, factor_score=score, factor_values=factor_values)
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
