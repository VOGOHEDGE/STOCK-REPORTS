import unittest
from datetime import date, datetime, timedelta, timezone

import collect as C

NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)
SPAN = C.WINDOW + C.SHOWN - 1


def row(close, base=None, high=None, low=None, traded=True, cap=1):
    return {"close": close, "high": high or close, "low": low or close, "base": base or close, "rate": 1.0, "cap": cap, "traded": traded}


def market_days(prices, market="kospi", count=SPAN):
    """{종목: [값 또는 row]}. 기준가는 따로 주지 않으면 전일 종가."""
    days = []
    for at in range(count):
        rows = {}
        for code, values in prices.items():
            value = values[at]
            if value is not None:
                before = values[at - 1] if at else None
                base = before["close"] if isinstance(before, dict) else before
                rows[code] = value if isinstance(value, dict) else row(value, base)
        days.append(((date(2026, 10, 1) + timedelta(days=at)).isoformat(), {"kospi": {}, "kosdaq": {}, market: rows}))
    return days


def marks(values):
    days = market_days({"A": values})
    line = C.series(days, "kospi", "A")
    return [C.extreme(line, at) for at in range(SPAN - C.SHOWN, SPAN)]


class Breadth(unittest.TestCase):
    def test_new_high_and_low(self):
        flat = [100] * (SPAN - 1)
        self.assertEqual(marks(flat + [101])[-1], "high")
        self.assertEqual(marks(flat + [99])[-1], "low")
        self.assertEqual(marks(flat + [100]), [None] * 5)                     # 같은 값은 새 기록이 아님

    def test_window_is_twenty_days_including_today(self):
        old = [100] * SPAN
        old[-1], old[-21] = 110, 200                                         # 21거래일째는 범위 밖
        self.assertEqual(marks(old)[-1], "high")
        old[-21], old[-20] = 100, 200
        self.assertIsNone(marks(old)[-1])

    def test_split_is_adjusted(self):
        values = [1000] * (SPAN - 1) + [row(202, base=200)]               # 5:1 분할 뒤 1% 상승
        self.assertEqual(marks(values)[-1], "high")
        values[-1] = row(200, base=200)
        self.assertIsNone(marks(values)[-1])

    def test_halted_and_newly_listed_are_skipped(self):
        self.assertIsNone(marks([100] * (SPAN - 1) + [row(120, base=100, traded=False)])[-1])
        self.assertIsNone(marks([None] * 10 + list(range(100, 100 + SPAN - 10)))[-1])

    def test_intraday_basis(self):
        days = market_days({"A": [100] * (SPAN - 1) + [row(100, 100, high=105, low=95)]})
        line = C.series(days, "kospi", "A")
        self.assertIsNone(C.extreme(line, SPAN - 1, "close"))
        self.assertEqual(C.extreme(line, SPAN - 1, "intraday"), "high")

    def test_sector_change_is_cap_weighted_and_split_adjusted(self):
        count = C.NEEDED
        big = [100] * (count - 1) + [row(110, 100, cap=1100)]                # 시작 시가총액 1000 → 1100
        split = [1000] * (count - 10) + [row(100, base=100, cap=100)] * 9 + [row(80, base=100, cap=80)]  # 10:1 분할 뒤 -20%
        young = [None] * (count - 3) + [10, 10, row(20, 10, cap=5000)]       # 기간 시작일 자료 없음 → 제외
        days = market_days({"A": big, "B": split, "N": young}, count=count)
        result = C.moves([(days[-1][1]["kospi"][code]["cap"], C.series(days, "kospi", code)) for code in "ABN"])
        self.assertEqual(result["change"], {"5": 7.27, "20": 7.27, "60": 7.27})   # 1180 / 1100
        self.assertEqual(result["rising"]["20"], 50)
        prior = C.moves([(days[-1][1]["kospi"][code]["cap"], C.series(days, "kospi", code)) for code in "AB"], 1)
        self.assertEqual((prior["change"]["5"], result["before5"]), (0.0, 0.0))    # 전일 기준·직전 5일에는 마지막 날 변화가 들어가지 않음

    def test_crosses(self):
        def marks(closes, short=5, long=20):
            places = C.positions([None if close is None else {"close": close} for close in closes], short, long)
            return C.turns(places)[-5:], places[-5:]
        down = [200 - at for at in range(60)]
        self.assertEqual(marks(down + [140, 300]), ([None] * 4 + ["golden"], [-1] * 4 + [1]))
        up = [100 + at for at in range(60)]
        self.assertEqual(marks(up + [160, 1]), ([None] * 4 + ["dead"], [1] * 4 + [-1]))
        self.assertEqual(marks(down + [140, 300], 20, 60)[0][-1], None)         # 긴 이동평균은 하루 급등으로 바뀌지 않음
        self.assertEqual(marks([100] * 65), ([None] * 5, [0] * 5))             # 두 선이 같으면 크로스 아님
        self.assertEqual(marks([None] * 10 + [100] * 12)[1], [None, None, None, None, None])
        touch = [200 - at for at in range(40)]
        flat = {"close": sum(touch[-19:]) / 19}                                # 닿기만 하고 다시 내려가면 크로스 아님
        self.assertNotIn("dead", marks(touch + [flat["close"]] + [100] * 5)[0])
        self.assertEqual(C.NEEDED, 71)

    def test_stock_signals(self):
        rules = C.read(C.RULES)["stockSignals"]
        def found(closes, volumes=None, bench=None):
            values = [None if close is None else {"close": close, "high": close, "low": close, "traded": True, "volume": (volumes or {}).get(at, 100)} for at, close in enumerate(closes)]
            return {kind: (side, at - len(values), *value) for kind, side, at, *value in C.stock_signals(values, {pair: C.positions(values, *spans) for pair, spans in C.CROSSES.items()}, bench or [100] * len(values), rules)}
        down = [200 - at for at in range(70)]
        got = found(down + [150, 152, 154], {71: 250})
        self.assertEqual((got["ma20"], got["rebound"], got["extreme"], got["volume"]), (("up", -3), ("up", -3), ("up", -3), ("up", -2, 2.5)))
        self.assertNotIn("ma60", got)                                            # 60일선은 아직 아래
        self.assertNotIn("ma20", found(down + [150, 152, 100]).keys() & {"up"})
        self.assertEqual(found(down + [150, 152, 100])["ma20"][0], "down")        # 되돌리면 돌파로 남기지 않음
        self.assertEqual(found([100] * 75), {})
        self.assertNotIn("ma20", found(down + [150, 152, 154, 156, 158, 160, 162, 164]))   # 5거래일이 지난 신호는 뺌
        weak = [100] * 40 + [90] * 33 + [120, 121]
        self.assertEqual(found(weak)["relative"], ("up", -2))
        self.assertNotIn("relative", found(weak, bench=[None] * 75))    # 지수가 없으면 판단하지 않음
        self.assertEqual(found([100] * 70 + [None] * 5), {})

    def test_signals_are_published_without_prices(self):
        data = self.sample()
        self.assertEqual({item["code"] for item in data["signals"]} & {"P", "Z"}, set())
        self.assertEqual(set(data["signals"][0]), {"code", "name", "market", "sector", "on"})
        self.assertEqual(next(item for item in data["signals"] if item["code"] == "A")["on"][-1][:2], ["extreme", "up"])

    def test_only_largest_stocks_count(self):
        prices = {f"S{n:03}": [row(100, cap=n)] * (C.NEEDED - 1) + [row(101, 100, cap=n)] for n in range(1, 311)}
        data = C.build(market_days(prices, count=C.NEEDED), {"kospi": {code: {"name": code, "sector": "화학"} for code in prices}}, NOW)
        self.assertEqual(data["markets"]["kospi"]["listed"], 300)
        self.assertNotIn("S010", [stock["name"] for stock in data["stocks"]["high"]])
        self.assertIn("S011", [stock["name"] for stock in data["stocks"]["high"]])

    def sample(self):
        days = market_days({"A": [100] * (C.NEEDED - 1) + [101], "B": [100] * (C.NEEDED - 1) + [90], "P": list(range(1, C.NEEDED + 1))}, count=C.NEEDED)
        for (_, both), (_, other) in zip(days, market_days({"K": list(range(200, 200 + C.NEEDED))}, "kosdaq", C.NEEDED)):
            both["kosdaq"] = other["kosdaq"]
        masters = {"kospi": {"A": {"name": "가", "sector": "화학"}, "B": {"name": "나", "sector": "금융"}, "Z": {"name": "폐지", "sector": "금융"}},
                   "kosdaq": {"K": {"name": "다", "sector": "화학"}}}
        return C.build(days, masters, NOW)

    def test_totals_match_sectors_and_excluded_stocks_do_not_count(self):
        data = self.sample()
        C.validate(data, today=date(2026, 12, 16))
        self.assertEqual((data["markets"]["kospi"]["listed"], data["markets"]["kospi"]["high"]), (2, [0, 0, 0, 0, 1]))  # 우선주 P 제외
        chem = next(s for s in data["sectors"] if s["name"] == "화학")
        self.assertEqual((chem["listed"], chem["high"]), (2, [1, 1, 1, 1, 2]))
        self.assertEqual([s["name"] for s in data["stocks"]["low"]], ["나"])

    def test_validate_refuses_bad_files(self):
        for change in (lambda d: d["sectors"][0]["high"].__setitem__(0, 9), lambda d: d["stocks"]["high"].pop(),
                       lambda d: d["crossStocks"]["5-20"]["golden"].append({}), lambda d: d["sectors"][0]["cross"]["20-60"]["dead"].__setitem__(1, 3),
                       lambda d: d["history"]["markets"]["kospi"]["high"].__setitem__(-1, 2), lambda d: d["history"]["dates"].pop(),
                       lambda d: d["signals"][0]["on"][0].__setitem__(2, "2026-01-01"), lambda d: d["signals"].append(d["signals"][0]),
                       lambda d: d.update(asOf="2026-12-30"), lambda d: d.update(days=d["days"][::-1])):
            data = self.sample()
            change(data)
            with self.assertRaises(ValueError):
                C.validate(data, today=date(2026, 12, 16))
        with self.assertRaises(ValueError):
            C.validate(self.sample(), {"asOf": "2026-12-15"}, date(2026, 12, 16))

    def test_universe_is_chosen_with_that_days_market_cap(self):
        rising = [row(100, cap=1)] * (C.NEEDED - 1) + [row(101, 100, cap=999)]      # 마지막 날에만 상위 300개에 들어옴
        prices = {f"S{n:03}": [row(100, cap=n)] * C.NEEDED for n in range(2, 302)}
        data = C.build(market_days({**prices, "A": rising}, count=C.NEEDED), {"kospi": {code: {"name": code, "sector": "A" if code == "A" else "화학"} for code in [*prices, "A"]}}, NOW)
        sector = next(s for s in data["sectors"] if s["name"] == "A")
        self.assertEqual(sector["recent"]["n"], [0] * 10 + [1])
        self.assertEqual(set(data["history"]["markets"]["kospi"]["n"]), {300})

    def test_history_joins_saved_days_and_refuses_gaps(self):
        days = market_days({"A": list(range(100, 180))}, count=80)
        for _, both in days:
            both["kosdaq"] = both["kospi"]
        masters = {market: {"A": {"name": "가", "sector": "화학"}} for market in C.SERVICES}
        index = {day: {market: {"close": 1000.0 + at, "turnover": 5} for market in C.SERVICES} for at, (day, _) in enumerate(days)}
        full = C.build(days, masters, NOW, index=index)
        C.validate(full, today=date(2026, 12, 20))
        old = C.build(days[:75], masters, NOW, index=index)["history"]
        self.assertEqual(C.build(days[9:], masters, NOW, index={day: index[day] for day, _ in days[-7:]}, saved=old)["history"], full["history"])
        self.assertEqual(full["history"]["markets"]["kospi"]["close"][-1], 1079.0)
        self.assertIsNone(full["history"]["markets"]["kospi"]["above20-60"][59])      # 자료가 모자란 날은 0이 아니라 빈 값
        with self.assertRaises(ValueError):
            C.build(days[9:], masters, NOW, index=index, saved=C.build(days[:65], masters, NOW, index=index)["history"])

    def test_days_skip_holidays_and_stop_when_nothing_is_new(self):
        closed, today = {date(2026, 12, 10)}, date(2026, 12, 16)
        def load(market, day, key):
            return {} if day in closed or day >= today else {"A": row(1)}
        days = C.recent_days("k", today, None, load)
        self.assertEqual((len(days), days[-1][0]), (C.NEEDED, "2026-12-15"))
        self.assertNotIn("2026-12-10", [day for day, _ in days])
        self.assertIsNone(C.recent_days("k", today, "2026-12-15", load))

    def test_parse_day(self):
        item = {"BAS_DD": "20261215", "ISU_CD": "KR7005930003", "TDD_CLSPRC": "1,010", "CMPPREVDD_PRC": "10", "FLUC_RT": "1.00",
                "TDD_HGPRC": "1,020", "TDD_LWPRC": "990", "ACC_TRDVOL": "5", "MKTCAP": "1,000"}
        listed = [{**item, "ISU_CD": f"{n:06}"} for n in range(800)] + [item]
        rows = C.parse_day(listed, "kospi", date(2026, 12, 15))
        self.assertEqual((rows["005930"]["base"], rows["005930"]["high"]), (1000, 1020))
        for broken in (listed[:10], listed + [item], [{**item, "BAS_DD": "20261214"}], listed + [{**item, "ISU_CD": "X", "TDD_LWPRC": "1,015"}]):
            with self.assertRaises(C.SourceError):
                C.parse_day(broken, "kospi", date(2026, 12, 15))
        self.assertEqual(C.parse_day([], "kospi", date(2026, 12, 15)), {})


if __name__ == "__main__":
    unittest.main()