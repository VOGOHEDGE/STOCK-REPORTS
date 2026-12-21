#!/usr/bin/env python3
"""코스피·코스닥 업종별 20영업일 신고가·신저가 종목 수, 이동평균 골든·데드크로스, 5·20·60거래일 등락률.

- 시세: KRX OPEN API 유가증권·코스닥 일별매매정보(KRX_API_KEY, 서비스별 이용신청 필요).
- 업종: 종목정보 파일의 KRX 업종 코드. 보통주만(우선주·스팩·ETF·ETN·리츠 제외).
- 지수: KRX OPEN API 코스피·코스닥 시리즈 일별시세정보의 ‘코스피’·‘코스닥’ 종가와 거래대금.
- 대상: 시가총액 상위 코스피 300개·코스닥 200개(LARGEST). 날짜마다 그날의 시가총액으로 다시 고른다(나중 정보를 쓰지 않음).
  종목정보는 현재 상장 종목만 있어 그 뒤 상장폐지된 종목은 과거 날짜에서 빠진다.
- 업종 등락률: 시가총액 가중. 최근 시가총액을 기간 시작일 값으로 되돌려 합계끼리 비교한다. 배당은 반영하지 않는다.
- 저장: 집계한 종목 수·업종 등락률·날짜별 시장 집계(history)와 최근일 해당 종목 이름, 종목별 새 신호(signals: 종류·방향·발생일)만. 종목별 시세 원본은 저장하지 않는다.
- 종목 신호 기준값(이동평균 기간·거래량 배수 등)은 rules.json의 stockSignals에서 읽는다.
- 실패하면 저장된 마지막 자료를 그대로 둔다. 표준 라이브러리만 사용한다.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sys
import tempfile
import time
import zipfile
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DATA = Path(__file__).resolve().parent / "data.json"
RULES = DATA.with_name("rules.json")
WINDOW, SHOWN = 20, 5
PERIODS = (5, 20, 60)                    # 업종 등락률 기간(거래일)
CROSSES = {"5-20": (5, 20), "20-60": (20, 60)}   # 종가 단순 이동평균
KEPT = 11                                # 업종별로 남기는 거래일 수(최근 5일·직전 5일과 전일 비교용)
LONGEST = max(*PERIODS, *(long for _, long in CROSSES.values()))
NEEDED = LONGEST + KEPT                  # 평소 실행에서 받는 거래일 수
BACKFILL, HISTORY = 310, 320             # 처음 만들 때 받는 거래일 수, history에 남기는 최대 거래일 수
COUNTS = ("n", "high", "low", "up5", "n5", "up20", "n20", "above5-20", "known5-20", "golden5-20", "dead5-20",
          "above20-60", "known20-60", "golden20-60", "dead20-60")
LARGEST = {"kospi": 300, "kosdaq": 200}
BASIS = "close"                          # close = 종가끼리, intraday = 장중 고가·저가끼리 비교
KST = timezone(timedelta(hours=9))
API = "https://data-dbg.krx.co.kr/svc/apis/sto/{}?basDd={:%Y%m%d}"
INDEX = "https://data-dbg.krx.co.kr/svc/apis/idx/{}_dd_trd?basDd={:%Y%m%d}"
SERVICES = {"kospi": "stk_bydd_trd", "kosdaq": "ksq_bydd_trd"}
NAMES = {"kospi": "코스피", "kosdaq": "코스닥"}
FEWEST = {"kospi": 700, "kosdaq": 1400}  # 하루 응답이 이보다 적으면 일부만 온 것으로 본다
MASTER = "https://new.real.download.dws.co.kr/common/master/{}_code.mst.zip"
LAYOUT = {  # 시장: (뒤쪽 길이, 스팩 위치, 우선주 위치, 그 사이 필드 폭)
    "kospi": (228, 19, 54, [2, 1, 4, 4, 4] + [1] * 26 + [9, 5, 5, 1, 1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1]),
    "kosdaq": (222, 14, 49, [2, 1, 4, 4, 4] + [1] * 21 + [9, 5, 5, 1, 1, 1, 2, 1, 1, 1, 2, 2, 2, 3, 1, 3, 12, 12, 8, 15, 21, 2, 7, 1]),
}
INDUSTRY = {
    "kospi": {"0005": "음식료·담배", "0006": "섬유·의류", "0007": "종이·목재", "0008": "화학", "0009": "제약", "0010": "비금속",
              "0011": "금속", "0012": "기계·장비", "0013": "전기·전자", "0014": "의료·정밀기기", "0015": "운송장비·부품", "0016": "유통",
              "0017": "전기·가스", "0018": "건설", "0019": "운송·창고", "0020": "통신", "0021": "금융", "0024": "증권", "0025": "보험",
              "0026": "일반서비스", "0027": "기타제조", "0028": "부동산", "0029": "IT 서비스", "0030": "오락·문화"},
    "kosdaq": {"1006": "일반서비스", "1009": "기타제조", "1010": "건설", "1011": "유통", "1013": "운송·창고", "1014": "금융", "1015": "오락·문화",
               "1019": "음식료·담배", "1020": "섬유·의류", "1021": "종이·목재", "1022": "출판·매체복제", "1023": "화학", "1024": "제약",
               "1025": "비금속", "1026": "금속", "1027": "기계·장비", "1028": "전기·전자", "1029": "의료·정밀기기", "1030": "운송장비·부품",
               "1031": "기타제조", "1032": "통신", "1033": "IT 서비스"},
}
# 종목정보 파일의 코스닥 종목에는 통신(1032)·IT 서비스(1033) 코드가 비어 있어 둘을 나누지 못하고 한 묶음으로 둔다.
UNKNOWN = {"kospi": "업종 미분류", "kosdaq": "코스닥 IT·통신 등"}


class SourceError(Exception):
    pass


def number(text):
    text = str(text).replace(",", "").strip()
    return float(text) if text not in ("", "-") else 0.0


# ── 자료 받기 ─────────────────────────────────────────────
def fetch(request, tries=3):
    for left in range(tries - 1, -1, -1):
        try:
            with urlopen(request, timeout=40) as response:
                return response.read()
        except HTTPError as exc:
            if exc.code in (401, 403):
                raise SourceError(f"HTTP {exc.code} · KRX OPEN API에서 해당 서비스 이용신청과 승인을 확인해 주세요.") from None
            problem = f"HTTP {exc.code}"
        except (URLError, TimeoutError, ConnectionError) as exc:
            problem = type(exc).__name__
        if left:
            time.sleep(3)
    raise SourceError(f"자료 요청 실패 · {problem}")


def listing(url, key, what, tries=3):
    """KRX OPEN API 목록. 가끔 깨진 응답이 와서 형식이 다르면 다시 받는다."""
    for left in range(tries - 1, -1, -1):
        raw = fetch(Request(url, headers={"AUTH_KEY": key, "Accept": "application/json"}))
        try:
            found = json.loads(raw)["OutBlock_1"]
            if isinstance(found, list):
                return found
        except (ValueError, KeyError, TypeError):
            pass
        if left:
            time.sleep(3)
    raise SourceError(f"{what} 응답 형식 확인 필요")


def day_rows(market, day, key):
    """하루치 전 종목. 휴장일·공표 전이면 빈 dict."""
    return parse_day(listing(API.format(SERVICES[market], day), key, f"{NAMES[market]} {day}"), market, day)


def index_row(market, day, key):
    """그날 지수 종가와 시장 전체 거래대금. 아직 공표되지 않았으면 None."""
    listed = listing(INDEX.format(market, day), key, f"{NAMES[market]} 지수 {day}")
    found = [item for item in listed if item["IDX_NM"].strip() == NAMES[market]]
    if not found:
        return None
    if len(found) > 1 or found[0]["BAS_DD"] != f"{day:%Y%m%d}" or number(found[0]["CLSPRC_IDX"]) <= 0:
        raise SourceError(f"{NAMES[market]} 지수 {day} 값 확인 필요")
    return {"close": number(found[0]["CLSPRC_IDX"]), "turnover": int(number(found[0]["ACC_TRDVAL"]))}


def parse_day(listed, market, day):
    rows = {}
    for item in listed:
        if item["BAS_DD"] != f"{day:%Y%m%d}":
            raise SourceError(f"{NAMES[market]} {day} 요청에 다른 날짜가 들어 있음")
        close = number(item["TDD_CLSPRC"])
        if close <= 0:
            continue
        code = item["ISU_CD"].strip()
        code = code[3:9] if len(code) == 12 else code
        if code in rows:
            raise SourceError(f"{NAMES[market]} {day} 종목 중복")
        high, low = number(item["TDD_HGPRC"]), number(item["TDD_LWPRC"])
        traded = number(item["ACC_TRDVOL"]) > 0 and high > 0 and low > 0
        if traded and not low <= close <= high:
            raise SourceError(f"{NAMES[market]} {day} 고가·저가·종가 순서 오류")
        rows[code] = {"close": close, "high": high if traded else close, "low": low if traded else close,
                      "base": close - number(item["CMPPREVDD_PRC"]), "rate": number(item["FLUC_RT"]), "cap": number(item["MKTCAP"]), "traded": traded,
                      "volume": number(item["ACC_TRDVOL"])}
    if rows and len(rows) < FEWEST[market]:
        raise SourceError(f"{NAMES[market]} {day} 종목 수 {len(rows)}개 · 일부만 수신")
    return rows


def recent_days(key, today, since=None, load=day_rows, needed=NEEDED):
    """최근 거래일 needed일. 가장 최근 거래일이 since와 같으면 None(새 자료 없음)."""
    found, day = [], today
    while len(found) < needed:
        if (today - day).days > needed * 2 + 20:
            raise SourceError("필요한 거래일 수를 채우지 못함")
        if day.weekday() < 5:
            both = {market: load(market, day, key) for market in SERVICES}
            filled = [bool(rows) for rows in both.values()]
            if all(filled):
                if not found and since == day.isoformat():
                    return None
                found.append((day.isoformat(), both))
            elif any(filled) and found:
                raise SourceError(f"{day} 한 시장 자료만 있음")
        day -= timedelta(days=1)
    return found[::-1]


def parse_master(text, market):
    tail, spac_at, preferred_at, widths = LAYOUT[market]
    result = {}
    for line in text.splitlines():
        if len(line) <= tail:
            continue
        head, rest, fields, at = line[:len(line) - tail + 1], line[-(tail - 1):], [], 0
        for width in widths:
            fields.append(rest[at:at + width].strip())
            at += width
        if fields[0] != "ST" or fields[spac_at] == "Y" or fields[preferred_at] not in ("", "0"):
            continue
        names = [INDUSTRY[market][code] for code in (fields[4], fields[3], fields[2]) if code in INDUSTRY[market]]
        result[head[:9].strip()] = {"name": head[21:].strip(), "sector": names[0] if names else UNKNOWN[market]}
    if len(result) < FEWEST[market]:
        raise SourceError(f"{NAMES[market]} 종목정보 {len(result)}개 · 형식 확인 필요")
    return result


def load_master(market):
    archive = zipfile.ZipFile(io.BytesIO(fetch(MASTER.format(market))))
    return parse_master(archive.read(archive.namelist()[0]).decode("cp949"), market)


# ── 계산 ─────────────────────────────────────────────────
def series(days, market, code):
    """액면분할·권리락은 거래소 기준가(종가−대비)와 전일 종가의 비율로 과거 값을 맞춘다."""
    result, factor = [None] * len(days), 1.0
    for at in range(len(days) - 1, -1, -1):
        row = days[at][1][market].get(code)
        if not row:
            break
        result[at] = {"close": row["close"] * factor, "high": row["high"] * factor, "low": row["low"] * factor, "traded": row["traded"],
                      "volume": row.get("volume", 0) / factor}
        before = days[at - 1][1][market].get(code) if at else None
        if before and row["base"] > 0:
            factor *= row["base"] / before["close"]
    return result


def extreme(values, at, basis=BASIS, window=WINDOW):
    """그날 값이 직전 window−1거래일의 모든 값을 넘으면 high, 모두 밑돌면 low. 자료가 모자라거나 거래정지면 None."""
    span = values[at - window + 1:at + 1]
    if at < window - 1 or None in span or not span[-1]["traded"]:
        return None
    top, bottom = ("high", "low") if basis == "intraday" else ("close", "close")
    slack = 1e-9
    if span[-1][top] > max(item[top] for item in span[:-1]) * (1 + slack):
        return "high"
    if span[-1][bottom] < min(item[bottom] for item in span[:-1]) * (1 - slack):
        return "low"
    return None


def positions(values, short, long):
    """날짜별 단기선 위치. 1=장기선 위, -1=아래, None=자료 부족. 두 선이 같으면 직전 위치를 잇는다."""
    places, sums, start = [], [0.0], 0
    for at, item in enumerate(values):
        if item is None:
            start = at + 1
        sums.append(sums[-1] + (item["close"] if item else 0))
        if at + 1 - start < long:
            places.append(None)
            continue
        fast, slow = (sums[-1] - sums[-1 - short]) / short, (sums[-1] - sums[-1 - long]) / long
        place = 0 if abs(fast - slow) <= slow * 1e-9 else 1 if fast > slow else -1
        places.append(place or (places[-1] if places and places[-1] is not None else 0))
    return places


def turns(places):
    """위치가 -1→1로 바뀐 날은 golden, 1→-1로 바뀐 날은 dead."""
    kinds = {(-1, 1): "golden", (1, -1): "dead"}
    return [kinds.get(pair) for pair in zip([None, *places], places)]


def turned(states, first, quiet):
    """마지막으로 방향이 바뀐 (위치, 방향). first 이후의 일이고 직전 quiet거래일 안에 같은 방향 전환이 없었을 때만."""
    changes = [(at, states[at]) for at in range(1, len(states)) if states[at] and states[at - 1] and states[at] != states[at - 1]]
    if not changes or changes[-1][0] < first or any(side == changes[-1][1] and changes[-1][0] - at <= quiet for at, side in changes[:-1]):
        return None
    return changes[-1]


def started(marks, first, quiet):
    """표시(1·-1)가 켜진 날 중 first 이후 가장 최근의 새 시작. 직전 quiet거래일에 같은 표시가 있었으면 이어진 것으로 본다."""
    for at in range(len(marks) - 1, first - 1, -1):
        if marks[at] and marks[at] not in marks[max(0, at - quiet):at]:
            return at, marks[at]
    return None


def stock_signals(values, places, bench, rules):
    """최근 SHOWN거래일에 새로 생겨 마지막 날까지 유효한 신호 [[종류, 방향, 위치, 값]]. 자료가 모자란 항목은 만들지 않는다."""
    last, quiet, found = len(values) - 1, rules["quietDays"], []
    first = last - SHOWN + 1
    if None in values[-SHOWN:] or not values[-1]["traded"]:
        return found

    def add(kind, hit, value=None):
        if hit:
            found.append([kind, "up" if hit[1] > 0 else "down", hit[0], *([value] if value is not None else [])])

    def moved(days, at=last):
        return values[at]["close"] / values[at - days]["close"] - 1 if at >= days and values[at - days] and values[at] else None
    for pair in CROSSES:
        add("cross" + pair, turned(places[pair], first, quiet))
    for window in rules["maWindows"]:
        hit = turned(positions(values, 1, window), first, quiet)
        add(f"ma{window}", hit)
        before, now = moved(rules["reboundAfterDays"]), moved(rules["reboundDays"])
        if window == rules["maWindows"][0] and hit and hit[1] > 0 and None not in (before, now) and before < 0 < now:
            add("rebound", hit)
    kinds = [{"high": 1, "low": -1}.get(extreme(values, at)) for at in range(len(values))]
    add("extreme", started(kinds, first, quiet))
    span, surge, ratios = rules["volumeWindow"], [0] * len(values), {}
    for at in range(max(span, first - quiet), len(values)):
        past = [item["volume"] if item else 0 for item in values[at - span:at]]
        if all(past) and values[at] and values[at]["volume"] >= rules["volumeMultiple"] * sum(past) / span:
            surge[at], ratios[at] = 1 if values[at]["close"] >= values[at - 1]["close"] else -1, round(values[at]["volume"] * span / sum(past), 1)
    hit = started(surge, first, quiet)
    add("volume", hit, ratios[hit[0]] if hit else None)
    days, gaps = rules["relativeDays"], [0] * len(values)
    for at in range(days, len(values)):
        own = moved(days, at)
        if own is not None and bench[at] and bench[at - days]:
            gap = own - (bench[at] / bench[at - days] - 1)
            gaps[at] = 1 if gap > 0 else -1 if gap < 0 else gaps[at - 1]
    add("relative", turned(gaps, first, quiet))
    return found


def moves(members, back=0):
    """[(시가총액, 조정 주가 배열)] 묶음의 기간별 등락률(%)과 오른 종목 비율(%). back=1이면 전일 기준.
    시가총액은 주가로 되돌린 시작일 값을 쓰고, 기간 시작일 자료가 없는 종목은 그 기간에서 뺀다."""
    def change(days, skip):
        pairs = []
        for cap, values in members:
            if len(values) > days + skip and cap > 0 and values[-1 - skip - days]:
                now, then = values[-1 - skip]["close"], values[-1 - skip - days]["close"]
                pairs.append((cap * now / values[-1]["close"], cap * then / values[-1]["close"]))
        start = sum(then for _, then in pairs)
        return (round((sum(now for now, _ in pairs) / start - 1) * 100, 2) if start else None,
                round(sum(now > then for now, then in pairs) / len(pairs) * 100) if pairs else None)
    found = {str(period): change(period, back) for period in PERIODS}
    return {"change": {key: value for key, (value, _) in found.items()}, "rising": {key: value for key, (_, value) in found.items()},
            "before5": change(5, back + 5)[0]}              # 최근 5일과 겹치지 않는 직전 5일 등락률


def tally(days, at, members, lines, basis=BASIS):
    """하루·한 묶음의 집계. members=그날 대상 종목, lines=종목별 (주가, 위치, 크로스)."""
    count = dict.fromkeys(COUNTS, 0)
    for code in members:
        values, places, kinds = lines[code]
        count["n"] += 1
        kind = extreme(values, at, basis)
        if kind:
            count[kind] += 1
        for period in (5, 20):
            if at >= period and values[at] and values[at - period]:
                count[f"n{period}"] += 1
                count[f"up{period}"] += values[at]["close"] > values[at - period]["close"]
        for pair in CROSSES:
            if places[pair][at] is not None:
                count["known" + pair] += 1
                count["above" + pair] += places[pair][at] == 1
            if kinds[pair][at]:
                count[kinds[pair][at] + pair] += 1
    ready = {"high": WINDOW - 1, "low": WINDOW - 1, "up5": 5, "n5": 5, "up20": 20, "n20": 20}
    ready.update({kind + pair: long for pair, (_, long) in CROSSES.items() for kind in ("above", "known", "golden", "dead")})
    return {name: value if at >= ready.get(name, 0) else None for name, value in count.items()}


def combine(groups):
    """같은 날 여러 묶음의 합계."""
    return {name: None if any(group[name] is None for group in groups) else sum(group[name] for group in groups) for name in COUNTS}


def share(part, whole):
    return round(part / whole * 100) if whole else None


def shown_counts(table):
    """화면 표에 쓰는 최근 SHOWN일 값."""
    recent = table[-SHOWN:]
    return {"listed": recent[-1]["n"], "high": [day["high"] for day in recent], "low": [day["low"] for day in recent],
            "cross": {pair: {"golden": [day["golden" + pair] for day in recent], "dead": [day["dead" + pair] for day in recent],
                             "above": [share(day["above" + pair], day["known" + pair]) for day in recent]} for pair in CROSSES}}


def build(days, masters, now, basis=BASIS, index=None, saved=None, rules=None):
    """index = {날짜: {시장: {"close","turnover"}}}, saved = 직전 저장본의 history(오래된 날짜를 이어 붙임)."""
    last = len(days) - 1
    if last < LONGEST:
        raise ValueError("거래일 수 부족")
    rules = rules or read(RULES)["stockSignals"]
    daily, sectors, groups, tracked = {}, {}, {}, []
    stocks, crossed = {"high": [], "low": []}, {name: {"golden": [], "dead": []} for name in CROSSES}
    for market, master in masters.items():
        chosen = []
        for _, both in days:
            rows = both[market]
            chosen.append(sorted((code for code in master if code in rows), key=lambda code: (-rows[code]["cap"], code))[:LARGEST[market]])
        lines = {}
        for code in {code for codes in chosen for code in codes}:
            values = series(days, market, code)
            places = {pair: positions(values, *spans) for pair, spans in CROSSES.items()}
            lines[code] = values, places, {pair: turns(places[pair]) for pair in CROSSES}
        daily[market] = [tally(days, at, codes, lines, basis) for at, codes in enumerate(chosen)]
        for slot, at in enumerate(range(last - KEPT + 1, last + 1)):
            split = {}
            for code in chosen[at]:
                split.setdefault(master[code]["sector"], []).append(code)
            for sector, codes in split.items():
                sectors.setdefault(sector, [[] for _ in range(KEPT)])[slot].append(tally(days, at, codes, lines, basis))
        today = days[-1][1][market]
        for code in chosen[-1]:
            info, (values, places, kinds) = master[code], lines[code]
            tracked.append((market, code, info, values, places))
            item = {"name": info["name"], "market": market, "sector": info["sector"], "change": round(today[code]["rate"], 2)}
            for name in ("", market, info["sector"]):
                groups.setdefault(name, []).append((today[code]["cap"], values))
            kind = extreme(values, last, basis)
            if kind:
                stocks[kind].append(item)
            for pair in CROSSES:
                if kinds[pair][-1]:
                    crossed[pair][kinds[pair][-1]].append(item)
    empty = dict.fromkeys(COUNTS, 0)
    table = {name: [combine(slot) if slot else empty for slot in slots] for name, slots in sectors.items() if slots[-1]}
    # 표는 최근 5일 동안 한 번이라도 대상이었던 업종을 모두 남겨야 시장 합계와 맞는다
    table.update({name: [combine(slot) if slot else empty for slot in slots] for name, slots in sectors.items() if any(slots[-SHOWN:])})
    whole = [combine(slot) for slot in zip(*daily.values())]
    for group in (stocks, *crossed.values()):
        for kind in group:
            group[kind].sort(key=lambda item: (item["sector"], item["name"]))
    history = join_history(days, daily, index or {}, saved)
    dates, signals = [day for day, _ in days], []
    closes = {market: dict(zip(history["dates"], history["markets"][market]["close"])) for market in masters}
    for market, code, info, values, places in tracked:
        found = stock_signals(values, places, [closes[market].get(day) for day in dates], rules)
        if found:
            signals.append({"code": code, "name": info["name"], "market": market, "sector": info["sector"],
                            "on": [[kind, side, dates[at], *value] for kind, side, at, *value in found]})
    signals.sort(key=lambda item: (item["sector"], item["name"]))
    return {"schemaVersion": 1, "asOf": days[-1][0], "updatedAt": now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": "한국거래소 통계정보(KRX OPEN API)", "window": WINDOW, "basis": basis, "largest": LARGEST, "periods": list(PERIODS),
            "total": {**moves(groups[""]), "prior": moves(groups[""], 1), "cross": shown_counts(whole)["cross"]}, "days": [day for day, _ in days[-SHOWN:]],
            "markets": {market: {"name": NAMES[market], **shown_counts(rows), **moves(groups.get(market, []))} for market, rows in daily.items()},
            "sectors": [{"name": name, **shown_counts(rows), **moves(groups.get(name, [])), "prior": moves(groups.get(name, []), 1),
                         "recent": {key: [day[key] for day in rows] for key in COUNTS}} for name, rows in sorted(table.items())],
            "stocks": stocks, "crossStocks": crossed, "signals": signals, "history": history}


def join_history(days, daily, index, saved):
    """날짜별 시장 집계. 이번에 온전히 계산한 날짜는 새 값을, 그보다 오래된 날짜는 저장된 값을 쓴다."""
    book = {}
    if saved:
        for at, day in enumerate(saved["dates"]):
            book[day] = {market: {key: values[at] for key, values in table.items()} for market, table in saved["markets"].items()}
    for at, (day, _) in enumerate(days):
        if at < LONGEST and saved:
            if day not in book and any(old < day for old in book):
                raise ValueError("저장된 날짜와 이어지지 않음 · --backfill로 다시 계산 필요")
            continue
        before = book.get(day, {})
        book[day] = {market: {**(index.get(day, {}).get(market) or {key: before.get(market, {}).get(key) for key in ("close", "turnover")}), **rows[at]}
                     for market, rows in daily.items()}
    dates = sorted(book)[-HISTORY:]
    return {"dates": dates, "markets": {market: {key: [book[day][market][key] for day in dates] for key in ("close", "turnover", *COUNTS)} for market in daily}}


def validate(data, before=None, today=None):
    today = today or datetime.now(KST).date()
    if data.get("schemaVersion") != 1 or len(data["days"]) != SHOWN or data["days"] != sorted(set(data["days"])):
        raise ValueError("날짜 또는 형식 오류")
    if data["asOf"] != data["days"][-1] or date.fromisoformat(data["asOf"]) > today:
        raise ValueError("기준일 오류")
    if before and before.get("asOf", "") > data["asOf"]:
        raise ValueError("저장본보다 오래된 자료")
    for kind in ("high", "low"):
        for slot in range(SHOWN):
            if sum(m[kind][slot] for m in data["markets"].values()) != sum(s[kind][slot] for s in data["sectors"]):
                raise ValueError("시장 합계와 업종 합계 불일치")
        if len(data["stocks"][kind]) != sum(m[kind][-1] for m in data["markets"].values()):
            raise ValueError("종목 목록과 종목 수 불일치")
    for pair in CROSSES:
        whole = data["total"]["cross"][pair]
        for kind in ("golden", "dead"):
            for groups in (data["markets"].values(), data["sectors"]):
                if [sum(slot) for slot in zip(*(group["cross"][pair][kind] for group in groups))] != whole[kind]:
                    raise ValueError("크로스 합계 불일치")
            if len(data["crossStocks"][pair][kind]) != whole[kind][-1]:
                raise ValueError("크로스 종목 목록과 종목 수 불일치")
        if None in whole["above"]:
            raise ValueError("이동평균 자료 없음")
    if len({item["code"] for item in data["signals"]}) != len(data["signals"]):
        raise ValueError("신호 종목 중복")
    if any(side not in ("up", "down") or day not in data["days"] for item in data["signals"] for _, side, day, *_ in item["on"]):
        raise ValueError("종목 신호 날짜 또는 방향 오류")
    history = data["history"]
    if history["dates"] != sorted(set(history["dates"])) or history["dates"][-SHOWN:] != data["days"]:
        raise ValueError("시계열 날짜 오류")
    for market, table in history["markets"].items():
        if any(len(values) != len(history["dates"]) for values in table.values()):
            raise ValueError("시계열 길이 오류")
        for kind in ("high", "low"):
            if table[kind][-SHOWN:] != data["markets"][market][kind]:
                raise ValueError("시계열과 표의 종목 수 불일치")
        for at in range(len(history["dates"])):
            for part, whole in (("high", "n"), ("low", "n"), ("up5", "n5"), ("up20", "n20"), ("above20-60", "known20-60"), ("above5-20", "known5-20")):
                if table[part][at] is not None and not 0 <= table[part][at] <= table[whole][at]:
                    raise ValueError("시계열 종목 수 초과")
        closes = table["close"]
        if any(a and b and not .7 < b / a < 1.31 for a, b in zip(closes, closes[1:])):
            raise ValueError("지수 하루 변동 범위 확인 필요")
    for group in (data["total"], *data["markets"].values()):
        if any(not isinstance(group["change"][str(period)], float) for period in data["periods"]):
            raise ValueError("시장 등락률 없음")
    for group in data["sectors"]:
        if any(value is not None and not -95 < value < 900 for value in group["change"].values()):
            raise ValueError("업종 등락률 범위 확인 필요")
    for slot in range(SHOWN):
        if any(s["high"][slot] + s["low"][slot] > s["recent"]["n"][KEPT - SHOWN + slot] for s in data["sectors"]):
            raise ValueError("종목 수 초과")


def read(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, default=DATA)
    parser.add_argument("--validate", action="store_true", help="저장된 파일만 검사")
    parser.add_argument("--compare", action="store_true", help="저장하지 않고 종가·장중 기준 결과를 함께 출력")
    parser.add_argument("--force", action="store_true", help="새 거래일이 없어도 다시 계산")
    parser.add_argument("--backfill", action="store_true", help=f"history를 {BACKFILL}거래일로 처음부터 다시 계산")
    args = parser.parse_args()
    key = os.environ.get("KRX_API_KEY", "").strip()
    try:
        saved = read(args.output)
        if args.validate:
            validate(saved)
            return
        if not key:
            raise SourceError("KRX_API_KEY가 없습니다.")
        now = datetime.now(KST)
        history = None if args.backfill else (saved or {}).get("history")
        complete = history and all(table["close"][-1] for table in history["markets"].values())
        missed = (now.date() - date.fromisoformat(history["dates"][-1])).days if history else 0
        days = recent_days(key, now.date(), saved["asOf"] if complete and not (args.force or args.compare) else None,
                           needed=NEEDED + max(0, missed - KEPT) if history else BACKFILL)
        if days is None:
            print(f"새 거래일 없음 · 최근 {saved['asOf']}")
            return
        masters = {market: load_master(market) for market in SERVICES}
        if args.compare:
            for basis in ("close", "intraday"):
                result = build(days, masters, now, basis)
                print(basis, result["days"], {m: (v["high"], v["low"]) for m, v in result["markets"].items()})
            return
        known = set(history["dates"][:-2]) if history else set()
        index = {day: {market: index_row(market, date.fromisoformat(day), key) for market in SERVICES} for day, _ in days if day not in known}
        result = build(days, masters, now, index=index, saved=history)
        validate(result, saved)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=args.output.parent, delete=False) as handle:
            json.dump(result, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
        os.chmod(handle.name, 0o644)
        os.replace(handle.name, args.output)
        print(f"{result['asOf']} · 신고가 {len(result['stocks']['high'])} · 신저가 {len(result['stocks']['low'])}")
    except (SourceError, ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile) as exc:
        text = str(exc).replace(key, "***") if key else str(exc)
        sys.exit(f"업종별 신고가·신저가 갱신 실패 · {text} · 기존 자료 유지")


if __name__ == "__main__":
    main()