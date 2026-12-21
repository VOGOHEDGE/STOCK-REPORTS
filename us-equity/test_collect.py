"""us-equity/collect.py 시험. 네트워크 없이 만든 응답만 쓴다(운영 자료와 무관)."""

import copy
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check  # noqa: E402
import collect as C  # noqa: E402

NY = ZoneInfo("America/New_York")
SRC = [{"label": "시험", "url": "https://example.com/"}]


def response(symbol, values, last, end_hour=16):
    days, day = [], last
    while len(days) < len(values):
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    days.reverse()
    at = lambda d, h: int(datetime(d.year, d.month, d.day, h, 0, tzinfo=NY).timestamp())
    return {"meta": {"symbol": symbol, "exchangeTimezoneName": "America/New_York",
                     "currentTradingPeriod": {"regular": {"end": at(last, end_hour)}}},
            "timestamp": [at(d, 10) for d in days], "indicators": {"quote": [{"close": list(values)}]}}


def base():
    return {"schemaVersion": 1, "index": "S&P 500", "day": "2026-01-07", "close": 5000.0, "changePct": 0.1,
            "maDay": "2026-01-07", "ma50": 4900.0, "ma200": 4800.0, "below50": False, "below200": False,
            "sources": SRC, "method": "수동 입력", "updatedAt": "2026-01-08T00:00:00Z",
            "market": {"vix": {"asOf": "2026-01-07", "close": 18.0, "changePct": 1.0, "sources": SRC},
                       "hyOas": {"asOf": "2026-01-06", "value": 3.0, "sources": SRC}},
            "history": [{"day": "2026-01-07", "close": 5000.0, "changePct": 0.1, "below50": False, "below200": False}]}


LAST = date(2026, 1, 8)
AFTER = datetime(2026, 1, 8, 18, 0, tzinfo=NY)
SPX = [5000.0] * 249 + [5100.0]
VIX = [20.0] * 9 + [22.0]


def getter(spx=SPX, vix=VIX, last=LAST):
    table = {"^GSPC": spx, "^VIX": vix}

    def get(symbol):
        if isinstance(table[symbol], Exception):
            raise table[symbol]
        return response(symbol, table[symbol], last)
    return get


class CollectTest(unittest.TestCase):
    def test_updates_both_and_keeps_manual_blocks(self):
        old = base()
        data, updated, errors = C.collect(old, AFTER, getter())
        self.assertEqual((updated, errors), (["S&P 500", "VIX"], []))
        self.assertEqual((data["day"], data["close"], data["changePct"]), ("2026-01-08", 5100.0, 2.0))
        self.assertEqual((data["ma50"], data["ma200"]), (5002.0, 5000.5))
        self.assertEqual((data["below50"], data["below200"]), (False, False))
        self.assertEqual([r["day"] for r in data["history"]], ["2026-01-07", "2026-01-08"])
        self.assertEqual((data["market"]["vix"]["close"], data["market"]["vix"]["changePct"]), (22.0, 10.0))
        self.assertEqual(data["market"]["hyOas"], old["market"]["hyOas"])
        self.assertEqual(old, base())
        self.assertEqual(check.validate(data, old, "2026-01-08"), [])

    def test_intraday_value_is_not_used(self):
        for clock in (datetime(2026, 1, 8, 15, 0, tzinfo=NY), datetime(2026, 1, 8, 16, 10, tzinfo=NY)):
            data, updated, errors = C.collect(base(), clock, getter())
            self.assertEqual((updated, errors, data), ([], [], base()))

    def test_same_or_older_day_changes_nothing(self):
        data, updated, _ = C.collect(base(), AFTER, getter(last=date(2026, 1, 7)))
        self.assertEqual((updated, data), ([], base()))

    def test_one_failure_keeps_old_value_and_updates_other(self):
        data, updated, errors = C.collect(base(), AFTER, getter(spx=C.SourceError("^GSPC 조회 실패")))
        self.assertEqual((updated, len(errors)), (["VIX"], 1))
        self.assertEqual((data["day"], data["close"]), ("2026-01-07", 5000.0))

    def test_out_of_range_value_is_rejected(self):
        data, updated, errors = C.collect(base(), AFTER, getter(spx=[5000.0] * 249 + [51.0]))
        self.assertEqual((updated, len(errors), data["close"]), (["VIX"], 1, 5000.0))

    def test_short_series_never_makes_ma200(self):
        data, updated, errors = C.collect(base(), AFTER, getter(spx=[5000.0] * 150))
        self.assertEqual((updated, len(errors), data["ma200"]), (["VIX"], 1, 4800.0))

    def test_malformed_response(self):
        bad = response("^GSPC", SPX, LAST)
        del bad["meta"]["currentTradingPeriod"]
        with self.assertRaises(C.SourceError):
            C.closes(bad, "^GSPC", AFTER)
        with self.assertRaises(C.SourceError):
            C.closes(response("^IXIC", SPX, LAST), "^GSPC", AFTER)

    def test_history_limit(self):
        old = copy.deepcopy(base())
        first = date(2026, 1, 7) - timedelta(days=check.HISTORY_KEEP - 1)
        old["history"] = [{**old["history"][0], "day": (first + timedelta(days=i)).isoformat()} for i in range(check.HISTORY_KEEP)]
        data, updated, _ = C.collect(old, AFTER, getter())
        self.assertIn("S&P 500", updated)
        self.assertEqual(len(data["history"]), check.HISTORY_KEEP)


if __name__ == "__main__":
    unittest.main()
