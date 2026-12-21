#!/usr/bin/env python3
"""us-equity/data.json(S&P 500·VIX 자동 수집값과 그 밖의 수동 입력값) 검증기.

S&P 500과 VIX는 collect.py가 하루 값만 받아 적고, 금리선물 확률·하이일드 스프레드·선행 P/E는
공개 기사·시세 페이지에서 확인한 값을 사람이(또는 예약 작업의 Claude가) 출처와 함께 적는다.
지수 시계열은 저장·재배포하지 않는다.
이 검사를 통과해야 커밋한다. 표준 라이브러리만 사용한다.

사용: python3 -I us-equity/check.py [--data PATH] [--against 이전.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data.json"
HISTORY_KEEP = 60


def is_day(text) -> bool:
    try:
        date.fromisoformat(str(text))
        return len(str(text)) == 10
    except ValueError:
        return False


# 라이선스 지표(금리선물 확률·VIX·하이일드 스프레드·밸류에이션)는 하루 값만 출처와 함께 적는다. 모두 선택 항목.
MARKET_FIELDS = {
    "fedwatch": {"hikeProb": (0, 100), "holdProb": (0, 100), "cutProb": (0, 100), "prevHikeProb": (0, 100)},
    "vix": {"close": (5, 150), "changePct": (-80, 300)},
    "hyOas": {"value": (1, 25), "weekAgo": (1, 25)},
    "valuation": {"forwardPE": (5, 60), "avg5y": (5, 60), "avg10y": (5, 60), "epsGrowthNextYear": (-80, 200)},
}


def validate_market(market: dict, today: str) -> list[str]:
    problems = []
    for name, block in market.items():
        if name not in MARKET_FIELDS:
            problems.append(f"market.{name}: 알 수 없는 항목")
            continue
        if block is None:
            continue
        if not is_day(block.get("asOf")) or block["asOf"] > today:
            problems.append(f"market.{name}: asOf 형식 오류 또는 미래 날짜")
        for key, (low, high) in MARKET_FIELDS[name].items():
            value = block.get(key)
            if value is not None and (not isinstance(value, (int, float)) or not low <= value <= high):
                problems.append(f"market.{name}.{key} 범위 밖")
        sources = block.get("sources") or []
        if not sources or any(not str(s.get("url", "")).startswith("https://") or not s.get("label") for s in sources):
            problems.append(f"market.{name}: 출처(label·https url) 필요")
    fed = market.get("fedwatch")
    if fed and all(isinstance(fed.get(k), (int, float)) for k in ("hikeProb", "holdProb", "cutProb")):
        if abs(fed["hikeProb"] + fed["holdProb"] + fed["cutProb"] - 100) > 1.5:
            problems.append("market.fedwatch: 확률 합계가 100%가 아님")
    return problems


def validate(data: dict, previous: dict | None = None, today: str | None = None) -> list[str]:
    problems = []
    today = today or datetime.now(timezone.utc).date().isoformat()
    if data.get("schemaVersion") != 1:
        problems.append("schemaVersion 불일치")
    day, close, change = data.get("day"), data.get("close"), data.get("changePct")
    if not is_day(day):
        problems.append("day 형식 오류(YYYY-MM-DD)")
    elif day > today:
        problems.append("미래 기준일")
    if not isinstance(close, (int, float)) or not 1000 <= close <= 50000:
        problems.append("close 범위 밖")
    if not isinstance(change, (int, float)) or not -25 <= change <= 25:
        problems.append("changePct 범위 밖")
    for key in ("below50", "below200"):
        if not isinstance(data.get(key), bool):
            problems.append(f"{key}는 true/false")
    for key in ("ma50", "ma200"):
        value = data.get(key)
        if value is not None and (not isinstance(value, (int, float)) or not 1000 <= value <= 50000):
            problems.append(f"{key} 범위 밖")
    for key, flag in (("ma50", "below50"), ("ma200", "below200")):
        if isinstance(data.get(key), (int, float)) and isinstance(close, (int, float)) and isinstance(data.get(flag), bool):
            if data[flag] != (close < data[key]):
                problems.append(f"{flag}가 종가·{key}와 맞지 않음")
    ma_day = data.get("maDay")
    if not is_day(ma_day) or (is_day(day) and ma_day > day):
        problems.append("maDay 형식 오류 또는 종가 기준일 이후")
    sources = data.get("sources") or []
    if not sources or any(not str(s.get("url", "")).startswith("https://") or not s.get("label") for s in sources):
        problems.append("출처(label·https url) 필요")
    history = data.get("history") or []
    days = [row.get("day") for row in history]
    if days != sorted(set(days)):
        problems.append("history 날짜 순서·중복 오류")
    if len(history) > HISTORY_KEEP:
        problems.append(f"history는 최근 {HISTORY_KEEP}건까지")
    if history and history[-1].get("day") != day:
        problems.append("history 마지막 날짜가 day와 다름")
    if history and history[-1].get("close") != close:
        problems.append("history 마지막 종가가 close와 다름")
    problems += validate_market(data.get("market") or {}, today)
    if previous and is_day(previous.get("day")) and is_day(day) and day < previous["day"]:
        problems.append(f"기준일 역행 {previous['day']} → {day}")
    if previous and is_day(day) and day == previous.get("day") and close != previous.get("close"):
        problems.append("같은 기준일의 종가가 바뀜(정정이면 method에 사유 기재 후 --allow-revision)")
    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data", type=Path, default=DATA)
    parser.add_argument("--against", type=Path)
    parser.add_argument("--allow-revision", action="store_true")
    args = parser.parse_args(argv)
    data = json.loads(args.data.read_text(encoding="utf-8"))
    previous = json.loads(args.against.read_text(encoding="utf-8")) if args.against and args.against.exists() else None
    problems = validate(data, previous)
    if args.allow_revision:
        problems = [p for p in problems if not p.startswith("같은 기준일")]
    for problem in problems:
        print("검증 실패 ·", problem, file=sys.stderr)
    print("검증 통과" if not problems else f"검증 실패 {len(problems)}건")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
