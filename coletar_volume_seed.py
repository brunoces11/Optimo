"""Salva uma semana de volume horário BTC-PERPETUAL em um CSV independente."""
import argparse
from datetime import datetime, timezone
import math
from pathlib import Path

from tempo_real import pagina_atual
from volume_deribit import atomic_csv


def coletar(destino: Path) -> tuple[int, int, int, float]:
    page = pagina_atual('1H', 168)
    candles = page['candles']
    if len(candles) != 168 or any(
        not isinstance(candle.get('volume'), (int, float))
        or not math.isfinite(candle['volume'])
        or candle['volume'] < 0
        for candle in candles
    ):
        raise ValueError('A Deribit não retornou 168 candles horários com volume válido.')
    if any(candles[index]['time'] != candles[index - 1]['time'] + 3600 for index in range(1, len(candles))):
        raise ValueError('A série de volume retornada contém lacunas ou duplicatas.')

    destino.parent.mkdir(parents=True, exist_ok=True)
    atomic_csv(destino, ['time', 'datetime_utc', 'volume_btc'], [
        {
            'time': candle['time'],
            'datetime_utc': datetime.fromtimestamp(candle['time'], timezone.utc).isoformat(),
            'volume_btc': format(candle['volume'], '.12g'),
        }
        for candle in candles
    ])
    return candles[0]['time'], candles[-1]['time'], len(candles), sum(candle['volume'] for candle in candles)


def main() -> None:
    parser = argparse.ArgumentParser(description='Coleta volume horário dos últimos sete dias sem alterar os arquivos OHLC principais.')
    parser.add_argument('--output', type=Path, default=Path(__file__).with_name('volume_btc_seed_7d.csv'))
    args = parser.parse_args()
    first, last, count, total = coletar(args.output)
    first_utc = datetime.fromtimestamp(first, timezone.utc).isoformat()
    last_utc = datetime.fromtimestamp(last, timezone.utc).isoformat()
    print(f'Arquivo: {args.output.resolve()}')
    print(f'Candles: {count} | primeiro: {first_utc} | último: {last_utc}')
    print(f'Volume acumulado da janela: {total:.8f} BTC')


if __name__ == '__main__':
    main()
