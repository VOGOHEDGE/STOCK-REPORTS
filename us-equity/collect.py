#!/usr/bin/env python3
"""S&P 500 종가·이동평균 위치와 VIX 종가를 자동으로 받아 us-equity/data.json을 갱신한다.

- 출처는 사이트의 다른 종가와 같은 Yahoo Finance 차트 응답(공개 재게시 조건 미확인).
- 이동평균은 받은 일별 종가로 계산하고, 파일에는 하루 값만 남긴다(지수 시계열은 저장하지 않음).
- 정규장이 끝난 거래일만 쓰고, 파일보다 새로운 거래일일 때만 바꾼다. 실패하면 기존 값을 그대로 둔다.
- 금리선물 확률·하이일드 스프레드·선행 P/E(market의 다른 블록)는 건드리지 않는다.

표준 라이브러리만 사용한다. 사용: python us-equity/collect.py [--data PATH] [--output PATH]
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check  # noqa: E402

DATA = check.DATA
HOSTS = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
SETTLE = timedelta(minutes=20)  # 정규장 종료 뒤 종가 반영 여유(prices/collect.py와 같은 기준)
METHOD = "자동 수집 · Yahoo Finance 차트 응답의 정규장 종가와 그 종가로 계산한 50일·200일 이동평균(지수 시계열은 저장하지 않음)"


class SourceError(Exception):
    pass


def page(symbol: str) -> str:
    return f"https://finance.yahoo.com/quote/{quote(symbol, safe='')}/history/"


def fetch(symbol: str) -> dict:
    last = None
    for host in HOSTS:
        url = f"https://{host}/v8/finance/chart/{quote(symbol, safe='')}?range=2y&interval=1d"
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                return json.loads(response.read())["chart"]["result"][0]
        except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, TypeError) as error:
            last = error
    raise SourceError(f"{symbol} 조회 실패 · {last}")


def closes(result: dict, symbol: str, now: datetime) -> list[tuple[str, float]]:
    """확정된 정규장 종가만 날짜순으로. 장중 값과 빈 날은 뺀다."""
    try:
        meta = result["meta"]
        if meta["symbol"] != symbol:
            raise SourceError(f"{symbol} 응답 종목 불일치")
        zone = ZoneInfo(meta["exchangeTimezoneName"])
        end = datetime.fromtimestamp(meta["currentTradingPeriod"]["regular"]["end"], zone)
        pairs = list(zip(result["timestamp"], result["indicators"]["quote"][0]["close"]))
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise SourceError(f"{symbol} 응답 형식 오류 · {error!r}") from error
    today, rows = now.astimezone(zone).date(), {}
    for epoch, value in pairs:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
            continue
        day = datetime.fromtimestamp(epoch, zone).date()
        if day > today or (day == today and (end.date() != day or now < end + SETTLE)):
            continue
        rows[day.isoformat()] = float(value)
    if len(rows) < 2:
        raise SourceError(f"{symbol} 확정 종가 부족")
    return sorted(rows.items())


def change(rows: list[tuple[str, float]]) -> float:
    return round((rows[-1][1] / rows[-2][1] - 1) * 100, 2)


def apply_sp500(data: dict, rows: list[tuple[str, float]]) -> bool:
    day, close = rows[-1][0], round(rows[-1][1], 2)
    if day <= data["day"]:
        return False
    if len(rows) < 200:
        raise SourceError(f"^GSPC 종가 {len(rows)}일치로는 200일 이동평균을 계산할 수 없음")
    ma50, ma200 = (round(sum(v for _, v in rows[-n:]) / n, 2) for n in (50, 200))
    row = {"day": day, "close": close, "changePct": change(rows), "below50": close < ma50, "below200": close < ma200}
    data.update({**row, "maDay": day, "ma50": ma50, "ma200": ma200, "method": METHOD,
                 "sources": [{"label": "S&P 500 종가·이동평균 계산(Yahoo Finance)", "url": page("^GSPC")}]})
    data["history"] = [*(data.get("history") or []), row][-check.HISTORY_KEEP:]
    return True


def apply_vix(data: dict, rows: list[tuple[str, float]]) -> bool:
    day = rows[-1][0]
    market = data.setdefault("market", {})
    if day <= ((market.get("vix") or {}).get("asOf") or ""):
        return False
    market["vix"] = {"asOf": day, "close": round(rows[-1][1], 2), "changePct": change(rows), "auto": True,
                     "sources": [{"label": "VIX 종가(Yahoo Finance)", "url": page("^VIX")}]}
    return True


def collect(previous: dict, now: datetime, get=fetch) -> tuple[dict, list[str], list[str]]:
    """새 자료, 바뀐 항목, 실패 이유. 항목 하나가 실패하거나 검사에 걸려도 다른 항목은 갱신한다."""
    data, updated, errors = copy.deepcopy(previous), [], []
    for name, symbol, apply in (("S&P 500", "^GSPC", apply_sp500), ("VIX", "^VIX", apply_vix)):
        trial = copy.deepcopy(data)
        try:
            if not apply(trial, closes(get(symbol), symbol, now)):
                continue
            problems = check.validate(trial, previous, now.astimezone(timezone.utc).date().isoformat())
            if problems:
                raise SourceError(f"{name} 검증 실패 · " + ", ".join(problems))
        except SourceError as error:
            errors.append(str(error))
            continue
        data = trial
        updated.append(name)
    if updated:
        data["updatedAt"] = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return data, updated, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    previous = json.loads(args.data.read_text(encoding="utf-8"))
    data, updated, errors = collect(previous, datetime.now(timezone.utc))
    for error in errors:
        print("::warning::미국 지수 수집 실패, 기존 값 유지 · " + error)
    print("갱신: " + (", ".join(updated) or "없음") + f" · S&P 500 {data['day']} · VIX {((data.get('market') or {}).get('vix') or {}).get('asOf')}")
    if updated or args.output:
        target = args.output or args.data
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, target)
    return 0  # 이 자료의 실패가 기업 종가·공시 갱신을 막지 않게 한다.


if __name__ == "__main__":
    sys.exit(main())
