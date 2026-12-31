"""Verificações determinísticas do detector, desempate e contagem paralela."""

import unittest
from pathlib import Path
import tempfile
from unittest.mock import patch

import pesquisar_agulhadas as research


def candles(step: int, count: int, highlighted: set[int] | None = None) -> list[dict]:
    highlighted = highlighted or set()
    rows = []
    for index in range(count):
        width = (6.0 if index in highlighted else 1.0 + (index % 2) * 0.2)
        rows.append({"time": index * step, "open": 100.0,
                     "high": 100.0 + width, "low": 100.0,
                     "close": 100.0, "volume": 10.0})
    return rows


class CandleResearchTests(unittest.TestCase):
    def test_score_uses_only_prior_same_duration_windows(self):
        rows = candles(research.HOUR, 500, {499})
        score = research.score_window(rows, 499, 1, research.HOURS_IN_REFERENCE)
        self.assertIsNotNone(score)
        self.assertGreater(score["z_score"], research.Z_THRESHOLD)
        self.assertAlmostEqual(score["amplitude_pct"], 6.0)

    def test_zero_reference_deviation_is_indeterminate_not_highlight(self):
        rows = [{"time": i * research.HOUR, "open": 100.0, "high": 101.0,
                 "low": 100.0, "close": 100.0, "volume": 1.0}
                for i in range(482)]
        score = research.score_window(rows, 481, 1, research.HOURS_IN_REFERENCE)
        self.assertIsNone(score["z_score"])
        self.assertEqual(research.scan_windows(rows, 481 * research.HOUR,
                                               482 * research.HOUR), [])

    def test_scan_includes_both_directions_and_one_candle_windows(self):
        rows = candles(research.HOUR, 501, {499, 500})
        rows[500].update(high=100.0, low=94.0)
        found = research.scan_windows(rows, 499 * research.HOUR, 501 * research.HOUR)
        singles = [row for row in found if row["duration"] == 1]
        self.assertEqual([row["start"] for row in singles], [499 * research.HOUR, 500 * research.HOUR])
        self.assertTrue(all(row["z_score"] > research.Z_THRESHOLD for row in singles))

    def test_greedy_tie_break_keeps_nonoverlap_and_links_discarded_candidates(self):
        entries = [
            {"candidate_id": "A", "start": 0, "end": 2, "duration": 2,
             "z_score": 3.0, "amplitude_pct": 3.0},
            {"candidate_id": "B", "start": 1, "end": 2, "duration": 1,
             "z_score": 4.0, "amplitude_pct": 4.0},
            {"candidate_id": "C", "start": 2, "end": 3, "duration": 1,
             "z_score": 3.0, "amplitude_pct": 3.0},
        ]
        representatives, linked = research.select_representatives(entries)
        self.assertEqual([row["candidate_id"] for row in representatives], ["B", "C"])
        self.assertEqual({row["candidate_id"]: row["representative_id"] for row in linked},
                         {"A": "M0001", "B": "M0001", "C": "M0002"})

    def test_subhour_counts_events_and_hours_separately(self):
        first_target = research.QUARTERS_IN_REFERENCE + 4
        rows = candles(research.QUARTER_HOUR, first_target + 4,
                       {first_target, first_target + 1, first_target + 2})
        start = first_target * research.QUARTER_HOUR
        hourly, events = research.count_subhour(rows, start, start + research.HOUR)
        self.assertEqual(len(events), 3)
        self.assertEqual(len(hourly), 1)
        self.assertTrue(hourly[0]["has_internal_highlight"])
        self.assertEqual(hourly[0]["highlighted_15m_count"], 3)

    def test_utc_parser_requires_hour_aligned_explicit_utc(self):
        self.assertEqual(research.parse_utc("2026-10-02T07:00:00Z"),
                         research.parse_utc("2026-10-02T07:00:00+00:00"))
        for value in ("2026-10-02T07:15:00Z", "2026-10-02T07:00:00"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                research.parse_utc(value)

    def test_synthetic_pipeline_writes_separate_outputs_without_network(self):
        start = 489 * research.HOUR
        end = start + 2 * research.HOUR
        hourly = candles(research.HOUR, 500, {489, 490})
        first_15m = start // research.QUARTER_HOUR
        quarter_hour = candles(research.QUARTER_HOUR, first_15m + 8)

        def supplied(resolution, requested_start, requested_end):
            self.assertEqual((requested_start, requested_end), (start, end))
            return hourly if resolution == "1H" else quarter_hour

        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as temporary:
            output = Path(temporary) / "synthetic-run"
            with patch.object(research, "collect_interval", side_effect=supplied):
                summary = research.run_research(start, end, output)
                self.assertEqual(summary["total_hours_in_period"], 2)
                self.assertEqual(summary["hourly_rows"], 2)
                self.assertTrue((output / "candidatas_1h.csv").exists())
                self.assertTrue((output / "movimentos_representativos.csv").exists())
                self.assertTrue((output / "candles_15m_destacados.csv").exists())
                self.assertTrue((output / "contagem_interna_por_hora.csv").exists())
                self.assertTrue((output / "resumo.json").exists())
                with self.assertRaises(FileExistsError):
                    research.run_research(start, end, output)


if __name__ == "__main__":
    unittest.main()
