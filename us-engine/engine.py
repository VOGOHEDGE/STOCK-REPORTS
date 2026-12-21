"""미국 매크로 판단 엔진(us-engine) — 순수 판정 함수만 둔다.

입력: 공개 자료 세 개(us-credit/data.json, us-macro/data.json, us-equity/data.json)를 읽은 dict,
판정 기준일(date), 규칙(rules.json을 읽은 dict), 직전 국면(선택). 파일을 읽거나 쓰지 않는다(run.py 담당).
같은 입력·규칙이면 같은 결과가 나오므로, as_of_view로 과거 날짜까지 자른 입력에 다시 적용하면 백테스트가 된다.

원칙
- 가중치·점수·확률을 만들지 않는다. 지표는 rules.json의 승인 임계값으로 우호·중립·비우호·혼재를 정하고,
  그룹·영역은 대표 지표 판정의 일치·상충만으로 묶는다(같은 그룹의 중복 지표는 한 번만 반영).
- 자료가 없거나 오래되면 미확인·판단 유보로 둔다. 수동(수기)·자동·계산 자료를 구분해 표시한다.
- 일간·주간은 1주·1개월·3개월, 월간은 1개월·3개월·6개월 변화만 계산한다. 하루 값(수기 스냅숏)은 변화를 만들지 않는다.

미국 매크로 화면의 유일한 판정 구현이다(2026-12-14 일원화 · 화면 점검표 JS와 us-regime/judge.py의 사본은 폐지).
화면은 latest.json·index.json·timeline.json을 그리기만 한다. 규칙을 바꾸면 rules.json(버전·changelog)과 이 파일만 고친다.
"""
from __future__ import annotations

import copy
import math
import re
from datetime import date, datetime, timedelta, timezone

PRECISION = {"bp": 0, "pct": 1, "pt": 1, "pp": 1, "k": 0}
CHANGE_UNIT = {"bp": "bp", "pct": "%", "pt": "pt", "pp": "%p", "k": "천 명"}
AREA_STATES = ("긍정", "중립", "부정", "미확인")
IMPACTS = ("우호", "중립", "비우호", "혼재", "미확인")


# ── 공통 도우미 ─────────────────────────────────────────────────────────────

def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def valid_day(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        date.fromisoformat(value)
        return True
    except ValueError:
        return False


def to_day(value):
    return date.fromisoformat(value) if isinstance(value, str) else value


def month_day(month):
    return f"{month}-01" if isinstance(month, str) and re.fullmatch(r"\d{4}-\d{2}", month) else None


def shift_month(day, months):
    year, month = divmod(day.year * 12 + day.month - 1 + months, 12)
    return date(year, month + 1, 1)


def epoch(day):
    return datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()


def clean(points):
    out = [[p[0], float(p[1])] for p in points or []
           if isinstance(p, (list, tuple)) and len(p) == 2 and valid_day(p[0]) and finite(p[1])]
    out.sort(key=lambda p: p[0])
    return out


def signed(value, digits=1):
    text = f"{value:+.{digits}f}"
    return text.replace("-", "−")


def credit_series(credit, key):
    row = ((credit or {}).get("series") or {}).get(key) or {}
    points = clean(row.get("points"))
    return (points if len(points) >= 2 else []), {"label": row.get("source"), "url": row.get("sourceUrl")}


def current_release(macro, kind):
    rid = ((macro or {}).get("current") or {}).get(kind)
    for item in (macro or {}).get("releases") or []:
        if item.get("id") == rid:
            return item
    return None


def equity_auto(equity):
    """S&P 500 값이 자동 수집분인지(us-equity/collect.py가 method에 남긴다). 표시 문구에만 쓴다."""
    return str((equity or {}).get("method") or "").startswith("자동")


def equity_valid(equity):
    """화면 usEquity와 같음 · 내장 대체값은 쓰지 않는다(없으면 가격 자료 미확인)."""
    if equity and equity.get("schemaVersion") == 1 and finite(equity.get("close")) and valid_day(equity.get("day")):
        return equity
    return None


# ── 1. 관측치 읽기 ──────────────────────────────────────────────────────────

SNAPSHOT_FIELD = {"fedwatch": "hikeProb", "vix": "close", "hyOas": "value", "valuation": "forwardPE"}


def observe(ind, inputs):
    """지표 하나의 관측치(날짜순 [날짜, 값])와 출처. 연결되지 않은 지표는 reason만 돌려준다."""
    spec = ind["input"]
    kind = spec["kind"]
    credit, macro, equity = inputs.get("credit") or {}, inputs.get("macro") or {}, inputs.get("equity") or {}
    if kind == "unconnected":
        return {"points": [], "source": None, "unconnected": spec.get("reason", "미연결")}
    if kind == "credit":
        points, source = credit_series(credit, spec["key"])
        return {"points": points, "source": source}
    if kind == "spread":
        a, source = credit_series(credit, spec["a"])
        b, _ = credit_series(credit, spec["b"])
        other = dict(map(tuple, b))
        points = [[d, round(v - other[d], 4)] for d, v in a if d in other]
        return {"points": points, "source": {"label": f"{source['label']} · 두 금리의 차 계산", "url": source["url"]}}
    if kind == "cpiDetail":
        detail = credit.get("cpiDetail") or {}
        row = next((s for s in detail.get("series") or [] if s.get("key") == spec["key"]), {}) or {}
        points = clean([[month_day(m), v] for m, v in (row.get("mom") or []) if isinstance(m, str)])
        return {"points": points, "source": {"label": detail.get("source"), "url": detail.get("sourceUrl")},
                "extra": {"yoy": row.get("yoy"), "seriesId": row.get("id")}}
    if kind == "ism":
        history = credit.get("ismHistory") or {}
        months = history.get("months") or {}
        points = clean([[month_day(m), (v or {}).get(spec["key"])] for m, v in months.items()])
        return {"points": points, "source": {"label": history.get("source"), "url": history.get("sourceUrl")}}
    if kind == "claims4":
        raw, source = credit_series(credit, "claims")
        points = [[raw[i][0], round(sum(p[1] for p in raw[i - 3:i + 1]) / 4, 1)] for i in range(3, len(raw))]
        return {"points": points, "source": {"label": f"{source['label']} · 4주 평균 계산", "url": source["url"]}}
    if kind == "price":
        row = (((macro.get("prices") or {}).get("series") or {}).get(spec["key"])) or {}
        return {"points": clean(row.get("closes")),
                "source": {"label": f"{row.get('name') or spec['key']} · Yahoo Finance 차트 응답", "url": row.get("source")}}
    if kind == "sp500":
        valid = equity_valid(equity)
        sources = (equity or {}).get("sources") or []
        label = sources[0].get("label") if equity_auto(equity) and sources else "S&P 500 수기 입력(공개 기사·시세 페이지 확인)"
        source = {"label": label, "url": sources[0].get("url") if sources else None}
        if not valid:
            return {"points": [], "source": source}
        history = clean([[h.get("day"), h.get("close")] for h in valid.get("history") or [] if isinstance(h, dict)])
        if not history or history[-1][0] != valid["day"]:
            history = [p for p in history if p[0] < valid["day"]] + [[valid["day"], float(valid["close"])]]
        return {"points": history, "source": source,
                "extra": {"below50": valid.get("below50"), "below200": valid.get("below200"), "maDay": valid.get("maDay") or valid["day"]}}
    if kind == "market":
        block = ((equity or {}).get("market") or {}).get(spec["key"])
        field = spec.get("field") or SNAPSHOT_FIELD[spec["key"]]
        if not isinstance(block, dict) or not valid_day(block.get("asOf")) or not finite(block.get(field)):
            return {"points": [], "source": None}
        sources = block.get("sources") or []
        return {"points": [[block["asOf"], float(block[field])]], "extra": block,
                "source": {"label": " · ".join(s["label"] for s in sources if s.get("label")) or None,
                           "url": sources[0].get("url") if sources else None}}
    if kind == "release":
        release = current_release(macro, spec["key"])
        values = (release or {}).get("values") or {}
        span = values.get("range")
        if not release or not (isinstance(span, list) and len(span) == 2 and all(finite(x) for x in span)):
            return {"points": [], "source": None}
        day = (release.get("releasedAt") or "")[:10] or release.get("period")
        return {"points": [[day, float(span[1])]], "extra": values,
                "source": {"label": "연준 FOMC 성명", "url": release.get("sourceUrl") or release.get("url")}}
    if kind == "fsiPart":
        parts = credit.get("fsiParts") or {}
        value = parts.get(spec["key"])
        _, source = credit_series(credit, "fsi")
        points = [[parts["date"], float(value)]] if valid_day(parts.get("date")) and finite(value) else []
        return {"points": points, "source": {"label": f"{source['label']} · 구성요소", "url": source["url"]}}
    raise ValueError(f"알 수 없는 입력 종류: {kind}")


# ── 2. 개별 지표 분석(수준·변화·방향·속도) ───────────────────────────────────

def change_of(kind, new, old):
    if kind == "bp":
        return round((new - old) * 100, 1)
    if kind == "pct":
        return round((new / old - 1) * 100, 2) if old else None
    return round(new - old, 3)


def point_before(points, target, tolerance):
    """target 이하이면서 tolerance일 안의 가장 늦은 관측치."""
    best = None
    for day, value in points:
        d = to_day(day)
        if d <= target and (target - d).days <= tolerance:
            best = [day, value]
        elif d > target:
            break
    return best


def window_changes(ind, points, rules):
    freq, kind = ind["frequency"], ind.get("change")
    snap = ind.get("snapshotChange")
    if snap and points:
        base = (observe_extra_value(ind, points, snap))
        if base is None:
            return [{"window": snap["window"], "change": None, "note": "자료 부족"}], snap["note"]
        return [{"window": snap["window"], "baseDate": None, "baseValue": base,
                 "change": change_of(snap["change"], points[-1][1], base), "unit": CHANGE_UNIT[snap["change"]]}], snap["note"]
    cfg = rules["windows"].get(freq)
    if not cfg or not kind:
        note = {"snapshot": "하루 값(스냅숏) · 기간 변화를 만들지 않음", "event": "회의별 결정 · 기간 변화 대신 직전 결정과 비교",
                "quarterly": "분기 자료"}.get(freq, "변화 계산 대상 아님")
        return [], note
    if not points:
        return [], "자료 없음"
    last_day, last_value = to_day(points[-1][0]), points[-1][1]
    out = []
    if freq == "monthly":
        index = {p[0]: p[1] for p in points}
        for label, months in zip(cfg["labels"], cfg["months"]):
            base_day = shift_month(last_day, -months).isoformat()
            if base_day in index:
                out.append({"window": label, "baseDate": base_day, "baseValue": index[base_day],
                            "change": change_of(kind, last_value, index[base_day]), "unit": CHANGE_UNIT[kind]})
            else:
                out.append({"window": label, "change": None, "note": "자료 부족"})
        note = "월간 지표 · 1개월·3개월·6개월 변화(같은 기준월끼리 비교)"
    else:
        for label, days in zip(cfg["labels"], cfg["days"]):
            base = point_before(points, last_day - timedelta(days=days), cfg["toleranceDays"])
            if base:
                out.append({"window": label, "baseDate": base[0], "baseValue": base[1],
                            "change": change_of(kind, last_value, base[1]), "unit": CHANGE_UNIT[kind]})
            else:
                out.append({"window": label, "change": None, "note": "자료 부족"})
        note = f"{'일간' if freq == 'daily' else '주간'} 지표 · 1주·1개월·3개월 변화(달력일 기준, 기준일 앞 {cfg['toleranceDays']}일 안의 관측치)"
    return out, note


def observe_extra_value(ind, points, snap):
    extra = ind.get("_extra") or {}
    value = extra.get(snap["field"])
    return float(value) if finite(value) else None


def direction_of(changes, cfg, kind):
    if not cfg:
        return "미확인"
    found = next((c for c in changes if c["window"] == cfg["directionWindow"]), None)
    if not found or found.get("change") is None:
        return "미확인"
    value = round(found["change"], PRECISION.get(kind, 1))
    return "상승" if value > 0 else "하락" if value < 0 else "보합"


def speed_of(changes, cfg, kind):
    if not cfg:
        return "미확인", ""
    short, long_ = cfg["speedPair"]
    spans = dict(zip(cfg["labels"], cfg.get("days") or cfg.get("months")))
    per = "하루" if cfg.get("days") else "한 달"
    a = next((c.get("change") for c in changes if c["window"] == short), None)
    b = next((c.get("change") for c in changes if c["window"] == long_), None)
    if a is None or b is None:
        return "미확인", ""
    ra, rb = a / spans[short], b / spans[long_]
    digits = PRECISION.get(kind, 1) + 2
    text = f"{short} {per} 평균 {signed(ra, digits)} vs {long_} {signed(rb, digits)}{CHANGE_UNIT.get(kind, '')}"
    if round(a, PRECISION.get(kind, 1)) == 0 and round(b, PRECISION.get(kind, 1)) == 0:
        return "변화 없음", text
    if ra * rb < 0:
        return "방향 전환", text
    return ("가속" if abs(ra) > abs(rb) else "둔화" if abs(ra) < abs(rb) else "유지"), text


def level_of(points, ind):
    """과거 대비 현재 수준: 보관 구간 안의 위치(하위 몇 %)와 고점·저점. 기술 통계일 뿐 판정에 쓰지 않는다."""
    extra = ind.get("_extra") or {}
    if ind["input"]["kind"] == "market" and ind["input"]["key"] == "valuation" and not ind["input"].get("field"):
        if finite(extra.get("avg10y")) and finite(extra.get("avg5y")) and points:
            pe = points[-1][1]
            return {"text": f"5년 평균 {extra['avg5y']}배·10년 평균 {extra['avg10y']}배 대비 {signed(pe - extra['avg10y'])}배(10년)"}
    if ind["input"]["kind"] == "market" and ind["input"]["key"] == "fedwatch" and finite(extra.get("prevHikeProb")):
        return {"text": f"직전 확인값 {extra.get('prevAsOf')} {extra['prevHikeProb']}% (발표 주기가 일정하지 않아 변화율로 계산하지 않음)"}
    if ind["input"]["kind"] == "release" and isinstance(extra.get("previousRange"), list):
        lo, hi = extra["previousRange"]
        return {"text": f"직전 범위 {lo:.2f}~{hi:.2f}% · 결정 {extra.get('action')} {extra.get('changeBp', '')}bp"}
    values = [p[1] for p in points]
    if len(values) < 3:
        return {"text": "비교 가능한 과거 자료 부족(보관 3개 미만)", "n": len(values)}
    current = values[-1]
    below = sum(1 for v in values if v < current)
    same = sum(1 for v in values if v == current)
    percentile = round((below + 0.5 * same) / len(values) * 100)
    high = list(max(points, key=lambda p: p[1]))
    low = list(min(points, key=lambda p: p[1]))
    high[1], low[1] = high[1] + 0.0, low[1] + 0.0  # −0.0 표시 방지
    return {"n": len(values), "from": points[0][0], "to": points[-1][0], "percentile": percentile,
            "high": {"date": high[0], "value": high[1]}, "low": {"date": low[0], "value": low[1]},
            "mean": round(sum(values) / len(values), 4),
            "text": f"보관 {len(values)}개({points[0][0]}~{points[-1][0]}) 중 하위 {percentile}% 위치 · 고점 {high[1]:g}({high[0]}) · 저점 {low[1]:g}({low[0]})"}


# ── 3. 지표 판정 규칙(화면 점검표와 같은 임계값) ─────────────────────────────

def oil_gap(points, p):
    if not points or len(points) < p["minObs"]:
        return None
    recent = [x[1] for x in points][-p["avgObs"]:]
    return (points[-1][1] / (sum(recent) / len(recent)) - 1) * 100


def claims_yoy(claims, end):
    """end 주까지 4주 평균의 전년 같은 4주 대비 변화율(%) · 화면 점검표와 같은 방식(364일 ±3일)."""
    if end < 3:
        return None
    avg = lambda part: sum(x[1] for x in part) / len(part)
    target = epoch(claims[end][0]) - 364 * 86400
    index = next((i for i, x in enumerate(claims[:end]) if abs(epoch(x[0]) - target) <= 3 * 86400), -1)
    if index < 3:
        return None
    return (avg(claims[end - 3:end + 1]) / avg(claims[index - 3:index + 1]) - 1) * 100


def rule_impact(name, inputs, p):
    """(판정, 근거). 판정은 우호·비우호·혼재·중립·미확인."""
    credit, macro = inputs.get("credit") or {}, inputs.get("macro") or {}
    market = ((inputs.get("equity") or {}).get("market")) or {}
    if name == "cpi":
        values = (current_release(macro, "cpi") or {}).get("values") or {}
        core, core_prev = values.get("coreMoM"), values.get("coreMoMPrev")
        shelter, shelter_prev = values.get("shelterMoM"), values.get("shelterMoMPrev")
        if not (finite(core) and finite(core_prev)):
            detail = {s.get("key"): clean([[month_day(m), v] for m, v in s.get("mom") or [] if isinstance(m, str)])
                      for s in ((credit.get("cpiDetail") or {}).get("series") or [])}
            c, s = detail.get("core") or [], detail.get("shelter") or []
            if len(c) < 2:
                return "미확인", "근원 CPI 전월비 2개월치 없음"
            core, core_prev = c[-1][1], c[-2][1]
            shelter, shelter_prev = (s[-1][1], s[-2][1]) if len(s) >= 2 else (None, None)
        shelter_up = finite(shelter) and finite(shelter_prev) and shelter > shelter_prev
        impact = "비우호" if core > core_prev else "우호" if core < core_prev and not shelter_up else "혼재"
        basis = f"근원 전월비 {signed(core_prev)}% → {signed(core)}%"
        if finite(shelter) and finite(shelter_prev):
            basis += f", 주거비 {signed(shelter_prev)}% → {signed(shelter)}%"
        return impact, basis
    if name == "employment":
        pay, _ = credit_series(credit, "payrolls")
        une, _ = credit_series(credit, "unrate")
        if len(pay) < 4 or len(une) < 4:
            return "미확인", "고용·실업률 4개월치 없음"
        monthly = pay[-1][1] - pay[-2][1]
        avg3 = (pay[-1][1] - pay[-4][1]) / 3
        rise = une[-1][1] - min(x[1] for x in une[-4:-1])
        impact = "비우호" if rise >= p["unrateRise"] else "우호" if avg3 >= p["avg3Min"] and monthly > 0 and rise <= 0 else "중립"
        return impact, f"고용 당월 {signed(monthly, 0)}천 명·3개월 평균 {signed(avg3, 0)}천 명, 실업률 {une[-1][1]:.1f}%(직전 3개월 저점 대비 {signed(rise)}%p)"
    if name == "claims":
        claims, _ = credit_series(credit, "claims")
        if len(claims) < p["minWeeks"]:
            return "미확인", f"주간 청구 {p['minWeeks']}주치 없음(전년 비교 불가)"
        yoy = claims_yoy(claims, len(claims) - 1)
        if yoy is None:
            return "미확인", "전년 같은 4주 자료 없음"
        recent = sum(x[1] for x in claims[-4:]) / 4
        impact = "비우호" if yoy >= p["burdenYoY"] else "우호" if yoy <= p["supportYoY"] else "중립"
        return impact, f"4주 평균 {recent:,.0f}건 · 전년 같은 4주 대비 {signed(yoy)}%"
    if name in ("ism", "ismPrices"):
        values = (current_release(macro, "ism") or {}).get("values") or {}
        if not (finite(values.get("pmi")) and finite(values.get("newOrders"))):
            months = (credit.get("ismHistory") or {}).get("months") or {}
            keys = sorted(months)
            if not keys:
                return "미확인", "ISM 자료 없음"
            last, prev = months[keys[-1]], (months[keys[-2]] if len(keys) > 1 else {})
            values = {**last, "pricesPrev": prev.get("prices")}
        if name == "ism":
            pmi, orders = values.get("pmi"), values.get("newOrders")
            if not (finite(pmi) and finite(orders)):
                return "미확인", "PMI·신규 주문 없음"
            line = p["line"]
            impact = "우호" if pmi >= line and orders >= line else "비우호" if pmi < line and orders < line else "혼재"
            return impact, f"PMI {pmi:.1f}·신규 주문 {orders:.1f}(기준 {line})"
        prices, prev = values.get("prices"), values.get("pricesPrev")
        if not (finite(prices) and finite(prev)):
            return "미확인", "가격지수 2개월치 없음"
        easing = prices < prev
        impact = "비우호" if not easing else "우호" if prices <= p["high"] else "혼재"
        return impact, f"가격지수 {prev:.1f} → {prices:.1f}(기준 {p['high']})"
    if name == "fomc":
        values = (current_release(macro, "fomc") or {}).get("values") or {}
        span = values.get("range")
        if not (isinstance(span, list) and len(span) == 2):
            return "미확인", "FOMC 결정 없음"
        action = values.get("action")
        word = {"raise": "인상", "cut": "인하"}.get(action, "동결")
        return {"raise": "비우호", "cut": "우호"}.get(action, "중립"), f"{word} · {span[0]:.2f}~{span[1]:.2f}%"
    if name == "fedwatch":
        fed = market.get("fedwatch") or {}
        if not finite(fed.get("hikeProb")):
            return "미확인", "금리선물 확률 없음"
        cut = fed.get("cutProb") or 0
        impact = "비우호" if fed["hikeProb"] >= p["line"] else "우호" if cut >= p["line"] else "중립"
        return impact, f"{fed.get('meeting', '다음')} 회의 인상 {fed['hikeProb']}%·인하 {cut}%(기준 {p['line']}%)"
    if name in ("tenYear", "realYield"):
        ten, _ = credit_series(credit, "ust10y")
        points = ten if name == "tenYear" else credit_series(credit, "real10y")[0]
        if len(points) <= p["lagObs"] or not ten:
            return "미확인", f"{p['lagObs'] + 1}거래일치 없음"
        change = (points[-1][1] - points[-(p["lagObs"] + 1)][1]) * 100
        impact = "우호" if change <= p["support"] else "비우호" if change >= p["burden"] else "중립"
        return impact, f"{points[-1][1]:.2f}% · {p['lagObs']}거래일 {signed(change, 0)}bp"
    if name == "gz":
        gz, _ = credit_series(credit, "gz")
        if len(gz) <= p["lagObs"]:
            return "미확인", "4개월치 없음"
        change = (gz[-1][1] - gz[-(p["lagObs"] + 1)][1]) * 100
        impact = "비우호" if change >= p["burden"] else "우호" if change <= p["support"] else "중립"
        return impact, f"{gz[-1][1]:.2f}%p · 3개월 {signed(change, 0)}bp"
    if name == "hy":
        hy = market.get("hyOas") or {}
        if not finite(hy.get("value")):
            return "미확인", "하이일드 스프레드 없음"
        if not finite(hy.get("weekAgo")):
            return "중립", f"{hy['value']:.2f}%p · 1주 전 값 없음"
        change = (hy["value"] - hy["weekAgo"]) * 100
        impact = "비우호" if change >= p["burden"] else "우호" if change <= p["support"] else "중립"
        return impact, f"{hy['value']:.2f}%p · 1주 {signed(change, 0)}bp"
    if name == "fsi":
        fsi, _ = credit_series(credit, "fsi")
        if len(fsi) <= p["lagObs"]:
            return "미확인", "21거래일치 없음"
        last, change = fsi[-1][1], fsi[-1][1] - fsi[-(p["lagObs"] + 1)][1]
        impact = ("비우호" if last > p["burdenLevel"] or change >= p["burdenChange"]
                  else "우호" if last <= p["burdenLevel"] and change < p["supportChange"] else "중립")
        return impact, f"{last:.2f}(0=평균) · 20거래일 {signed(change, 2)}"
    if name == "oil":
        w = oil_gap(credit_series(credit, "wti")[0], p)
        b = oil_gap(credit_series(credit, "brent")[0], p)
        if w is None:
            return "미확인", "WTI 22거래일치 없음"
        below = lambda g: g is not None and g <= -p["gap"]
        above = lambda g: g is not None and g >= p["gap"]
        impact = ("우호" if below(w) and (b is None or below(b)) else "비우호" if above(w) or above(b)
                  else "혼재" if below(w) or below(b) else "중립")
        return impact, f"50거래일 평균 대비 WTI {signed(w)}%" + (f"·브렌트 {signed(b)}%" if b is not None else "")
    if name == "dollar":
        usd, _ = credit_series(credit, "dollar")
        gap = oil_gap(usd, p) if len(usd) > 21 else None
        if gap is None:
            return "미확인", "22거래일치 없음"
        impact = "비우호" if gap >= p["gap"] else "우호" if gap <= -p["gap"] else "중립"
        return impact, f"50거래일 평균 대비 {signed(gap, 2)}%"
    if name == "vix":
        vix = market.get("vix") or {}
        if not finite(vix.get("close")):
            return "미확인", "VIX 없음"
        impact = "비우호" if vix["close"] > p["burden"] else "우호" if vix["close"] < p["support"] else "중립"
        return impact, f"VIX {vix['close']:.2f}(기준 {p['support']}·{p['burden']})"
    if name == "pe":
        val = market.get("valuation") or {}
        if not finite(val.get("forwardPE")):
            return "미확인", "선행 P/E 없음"
        if not finite(val.get("avg10y")):
            return "중립", f"선행 P/E {val['forwardPE']}배 · 10년 평균 없음"
        gap = val["forwardPE"] - val["avg10y"]
        impact = "우호" if gap <= -p["gap"] else "비우호" if gap >= p["gap"] else "중립"
        return impact, f"선행 P/E {val['forwardPE']}배 · 10년 평균 대비 {signed(gap)}배"
    if name == "sp500":
        equity = equity_valid(inputs.get("equity"))
        if not equity or not isinstance(equity.get("below50"), bool) or not isinstance(equity.get("below200"), bool):
            return "미확인", "S&P 500 이평 위치 없음"
        b50, b200 = equity["below50"], equity["below200"]
        impact = "비우호" if b50 and b200 else "우호" if not b50 and not b200 else "혼재"
        side = lambda below: "아래" if below else "위"
        return impact, f"{equity.get('maDay') or equity['day']} 기준 50일선 {side(b50)}·200일선 {side(b200)}{'' if equity_auto(equity) else '(수기)'}"
    raise ValueError(f"알 수 없는 규칙: {name}")


def analyze_indicator(ind, inputs, rules, asof):
    obs = observe(ind, inputs)
    ind = {**ind, "_extra": obs.get("extra")}
    points = obs["points"]
    cfg = rules["windows"].get(ind["frequency"])
    out = {k: ind.get(k) for k in ("id", "label", "group", "role", "origin", "frequency", "unit")}
    out["area"] = rules["groups"][ind["group"]]["area"]
    if ind.get("caveat"):
        out["caveat"] = ind["caveat"]
    unknown = {"environment": "미확인", "environmentReason": "자료 부족", "direction": "미확인", "directionReason": "자료 부족",
               "directionBasis": None, "speed": "미확인", "speedReason": "자료 부족", "leading": False, "turn": None}
    if obs.get("unconnected"):
        return {**out, "status": "미연결", "current": None, "asOf": None, "source": None, "level": None, "changes": [],
                "changeNote": None, "move": "미확인", "pace": "미확인", "impact": "미확인", "impactBasis": None,
                "basis": obs["unconnected"], "effective": "미확인", **unknown,
                "environmentReason": "미연결", "directionReason": "미연결", "speedReason": "미연결"}
    changes, change_note = window_changes(ind, points, rules)
    kind = ind.get("change")
    out.update({
        "source": obs["source"],
        "current": {"date": points[-1][0], "value": points[-1][1]} if points else None,
        "asOf": points[-1][0] if points else None,
        "level": level_of(points, ind) if points else None,
        "changes": changes,
        "changeNote": change_note,
        "move": direction_of(changes, cfg, kind) if kind else "미확인",
    })
    out["pace"], out["speedText"] = speed_of(changes, cfg, kind) if kind else ("미확인", "")
    if ind.get("snapshotChange") and changes and changes[0].get("change") is not None:
        value = round(changes[0]["change"], PRECISION[ind["snapshotChange"]["change"]])
        out["move"] = "상승" if value > 0 else "하락" if value < 0 else "보합"
    if not points:
        out.update({"status": "미확인", "impact": "미확인", "impactBasis": None, "basis": "자료 없음 또는 형식 오류", "effective": "미확인", **unknown})
        return out
    age = (asof - to_day(points[-1][0])).days
    out["ageDays"] = age
    out["status"] = "오래됨" if age > ind["staleDays"] else "정상"
    if ind.get("rule"):
        impact, basis = rule_impact(ind["rule"], inputs, rules["rules"][ind["rule"]])
        out.update({"impact": impact, "impactBasis": "규칙", "basis": f"{basis} — {rules['rules'][ind['rule']]['text']}"})
    else:
        good, direction = ind.get("good"), out["move"]
        if good and direction in ("상승", "하락"):
            impact = "우호" if (direction == "상승") == (good == "up") else "비우호"
            basis = f"{cfg['directionWindow'] if cfg else ''} 방향 {direction} · {'낮을수록' if good == 'down' else '높을수록'} 주식에 우호(보조 지표 · 영역 판단 미반영)"
        else:
            impact = "중립"
            basis = "방향 해석 없음 · 교차 검증용 보조 지표" if not good else f"방향 {direction} · 보조 지표"
        out.update({"impact": impact, "impactBasis": "방향", "basis": basis})
    if out["status"] == "오래됨":
        out["basis"] += f" · 마지막 관측 {age}일 전(기준 {ind['staleDays']}일)이라 판정에 쓰지 않음"
    out["effective"] = out["impact"] if out["status"] == "정상" and ind["role"] == "대표" and ind.get("rule") else "미확인"
    assess(ind, out, points, changes, cfg, rules, inputs)
    return out


# ── 2-2. 현재 환경·최근 방향·변화 속도 분리 ─────────────────────────────────

LEVEL_OF_IMPACT = {"우호": "긍정", "비우호": "부정", "중립": "중립", "혼재": "중립"}


def classify(change, good, band, prec):
    if change is None:
        return None
    if abs(change) < band or round(change, prec) == 0:
        return "유지"
    return "개선" if (change < 0) == (good == "down") else "악화"


def assess(ind, out, points, changes, cfg, rules, inputs):
    """out에 environment·direction·speed·leading·turn을 채운다. 이유(…Reason)로 자료 부족과 기준 없음을 구분."""
    spec = rules["assessment"]
    stale = out["status"] != "정상"
    # 현재 환경
    if stale:
        out["environment"], out["environmentReason"] = "미확인", f"자료 {out['status']}"
    elif ind.get("rule") and ind["role"] == "대표":
        level = LEVEL_OF_IMPACT.get(out["impact"])
        out["environment"] = level or "미확인"
        out["environmentReason"] = ("승인 점검표 판정" + (" · 혼재" if out["impact"] == "혼재" else "")) if level else "자료 부족"
    else:
        out["environment"], out["environmentReason"] = "미확인", "수준 기준 없음(보조 지표)"
    # 최근 방향
    mode = spec["modes"].get(ind["id"], {})
    band_info = spec["bands"].get(ind["id"], {})
    band, kind = band_info.get("band", 0), ind.get("change")
    prec = PRECISION.get(kind, 1)
    extra = ind.get("_extra") or {}
    out["directionBasis"], out["speed"], out["speedReason"] = None, "미확인", "방향이 개선·악화가 아님"
    if stale:
        out["direction"], out["directionReason"] = "미확인", f"자료 {out['status']}"
    elif mode.get("mode") == "action":
        action = extra.get("action")
        out["direction"] = {"raise": "악화", "cut": "개선"}.get(action, "유지")
        out["directionReason"] = mode["text"]
        out["directionBasis"] = {"raise": "인상", "cut": "인하"}.get(action, "동결")
    elif mode.get("mode") == "previous":
        prev, cur = extra.get(mode["field"]), points[-1][1]
        if finite(prev):
            out["direction"] = classify(cur - prev, mode["good"], 0, 1)
            out["directionReason"] = mode["text"]
            out["directionBasis"] = f"{extra.get(mode['dateField'])} {prev:g} → {cur:g}"
        else:
            out["direction"], out["directionReason"] = "미확인", "직전 확인값 없음"
    elif mode.get("mode") == "yoy":
        claims, _ = credit_series((inputs.get("credit") or {}), "claims")
        now, before = (claims_yoy(claims, len(claims) - 1), claims_yoy(claims, len(claims) - 5)) if len(claims) > 8 else (None, None)
        if now is None or before is None:
            out["direction"], out["directionReason"] = "미확인", "전년 대비 비교 자료 부족(4주 전 기준)"
        else:
            out["direction"] = classify(now - before, "down", 0, 1)
            out["directionReason"] = mode["text"]
            out["directionBasis"] = f"전년 대비 {signed(before)}% → {signed(now)}%(4주 전 → 최근)"
    elif not ind.get("good"):
        out["direction"], out["directionReason"] = "미확인", "방향 해석 기준 없음(교차 검증용)"
    elif not changes:
        out["direction"], out["directionReason"] = "미확인", "하루 값 · 기간 변화 없음"
    else:
        window = ind["snapshotChange"]["window"] if ind.get("snapshotChange") else cfg["directionWindow"]
        found = next((c for c in changes if c["window"] == window), None)
        if not found or found.get("change") is None:
            out["direction"], out["directionReason"] = "미확인", f"{window} 비교 자료 부족"
        else:
            unit = CHANGE_UNIT.get(ind["snapshotChange"]["change"] if ind.get("snapshotChange") else kind, "")
            out["direction"] = classify(found["change"], ind["good"], band, prec if not ind.get("snapshotChange") else 0)
            out["directionReason"] = band_info.get("source") or "표시 정밀도 기준(별도 임계값 없음)"
            out["directionBasis"] = f"{window} {signed(found['change'], 2 if unit in ('%', 'pt', '%p') else 0)}{unit}"
            # 변화 속도 · 새로 바뀐 방향
            if out["direction"] in ("개선", "악화") and cfg and not ind.get("snapshotChange"):
                pace = out["pace"]
                if pace == "가속":
                    out["speed"] = f"{out['direction']} 가속"
                elif pace in ("둔화", "방향 전환"):
                    out["speed"] = f"{out['direction']} 둔화"
                out["speedReason"] = out.get("speedText") or ""
            if cfg and not ind.get("snapshotChange"):
                short, long_ = cfg["speedPair"][0], cfg["directionWindow"]
                spans = dict(zip(cfg["labels"], cfg.get("days") or cfg.get("months")))
                sc = next((c.get("change") for c in changes if c["window"] == short), None)
                if short != long_ and sc is not None:
                    recent = classify(sc, ind["good"], band * spans[short] / spans[long_], prec)
                    out["shortDirection"] = recent
                    if recent == "개선" and out["direction"] in ("악화", "유지"):
                        out["turn"] = "새로 개선"
                    elif recent == "악화" and out["direction"] in ("개선", "유지"):
                        out["turn"] = "새로 악화"
    out.setdefault("turn", None)
    out["leading"] = out["environment"] == "부정" and out["direction"] == "개선"


# ── 4. 그룹·영역 묶기(중복 지표는 그룹 단위로 한 번) ─────────────────────────

def combine(states):
    known = [s for s in states if s in ("우호", "중립", "비우호", "혼재")]
    if not known:
        return "판단 유보", False
    pos, neg = "우호" in known, "비우호" in known
    if "혼재" in known or (pos and neg):
        return "중립", True
    return ("우호" if pos else "비우호" if neg else "중립"), False


def combine_level(levels):
    known = [s for s in levels if s in ("긍정", "중립", "부정")]
    if not known:
        return "미확인", False
    pos, neg = "긍정" in known, "부정" in known
    if pos and neg:
        return "중립", True
    return ("긍정" if pos else "부정" if neg else "중립"), False


def combine_direction(directions):
    known = [s for s in directions if s in ("개선", "유지", "악화")]
    if not known:
        return "미확인", False
    up, down = "개선" in known, "악화" in known
    if up and down:
        return "유지", True
    return ("개선" if up else "악화" if down else "유지"), False


def combine_speed(speeds, direction):
    if direction not in ("개선", "악화"):
        return "미확인"
    same = {s for s in speeds if s.startswith(direction)}
    return same.pop() if len(same) == 1 else "미확인"


def summarize(members):
    """대표 지표 묶음의 환경·방향·속도. 대표 방향이 모두 미확인이면 보조 지표 방향으로 대리."""
    reps = [r for r in members if r["role"] == "대표"]
    level, level_conflict = combine_level([r["environment"] for r in reps])
    if any(r["impact"] == "혼재" and r["environment"] == "중립" for r in reps) and level != "미확인":
        level, level_conflict = "중립", True  # 지표 내부 혼재는 긍정·부정이 함께 있는 것으로 본다
    pool, proxy = reps, False
    if all(r["direction"] == "미확인" for r in reps):
        aux = [r for r in members if r["role"] != "대표" and r["direction"] != "미확인"]
        if aux:
            pool, proxy = aux, True
    direction, dir_conflict = combine_direction([r["direction"] for r in pool])
    speed = combine_speed([r["speed"] for r in pool if r["direction"] == direction], direction)
    used = [{"id": r["id"], "asOf": r.get("asOf"), "environment": r["environment"], "direction": r["direction"]} for r in reps + (pool if proxy else [])]
    return {"environment": level, "environmentConflict": level_conflict, "direction": direction, "directionConflict": dir_conflict,
            "directionProxy": proxy, "speed": speed, "leading": level == "부정" and direction == "개선", "used": used}


def aggregate(results, rules):
    groups = {}
    for name, meta in rules["groups"].items():
        members = [r for r in results if r["group"] == name]
        reps = [r for r in members if r["role"] == "대표"]
        state, conflicted = combine([r["effective"] for r in reps])
        groups[name] = {"area": meta["area"], "state": state, "conflicted": conflicted,
                        "representatives": [r["id"] for r in reps], "auxiliary": [r["id"] for r in members if r["role"] != "대표"],
                        "note": meta.get("note"), **summarize(members)}
    areas = {}
    for area in rules["areas"]:
        mine = {n: g for n, g in groups.items() if g["area"] == area}
        state, conflicted = combine([g["state"] for g in mine.values()])
        level, level_conflict = combine_level([g["environment"] for g in mine.values()])
        direction, dir_conflict = combine_direction([g["direction"] for g in mine.values()])
        areas[area] = {"state": state, "conflicted": conflicted or any(g["conflicted"] for g in mine.values()),
                       "groups": list(mine),
                       "environment": level, "environmentConflict": level_conflict or any(g["environmentConflict"] for g in mine.values()),
                       "direction": direction, "directionConflict": dir_conflict or any(g["directionConflict"] for g in mine.values()),
                       "speed": combine_speed([g["speed"] for g in mine.values() if g["direction"] == direction], direction),
                       "leading": level == "부정" and direction == "개선",
                       "used": [u for g in mine.values() for u in g["used"]]}
    return groups, areas


# ── 5. 교차 검증 ──────────────────────────────────────────────────────────

def _check(cid, title, status, text, used, stress=False, support=False, notes=None):
    return {"id": cid, "title": title, "status": status, "text": text, "indicators": used,
            "stress": stress, "support": support, "notes": notes or []}


def rule_direction(ind):
    """금리·스프레드처럼 낮을수록 우호인 대표 지표의 방향을 승인 임계값 판정으로 읽는다(작은 흔들림을 방향으로 보지 않음)."""
    return {"우호": "하락", "비우호": "상승", "중립": "보합"}.get(ind["effective"], "미확인")


def cross_checks(I, G, A):
    checks = []
    ten = rule_direction(I["ust10y"])
    growth, jobs = A["경기"]["state"], A["고용"]["state"]
    spreads = G["신용스프레드"]["state"]

    # ① 금리 × 경기 × 신용스프레드
    used = ["ust10y", "ism", "employment", "gz", "hyOas"]
    if ten == "미확인" or growth == "판단 유보" or spreads == "판단 유보":
        checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "자료 부족", "10년물 방향·경기·신용스프레드 중 판단 불가 항목 있음", used))
    elif ten == "하락":
        if growth == "비우호" or spreads == "비우호":
            why = " · ".join(x for x in ["경기 비우호" if growth == "비우호" else "", "신용스프레드 비우호" if spreads == "비우호" else ""] if x)
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "상충",
                                 f"10년물 하락(20거래일 −15bp 이하)이지만 {why} · 성장 둔화·위험 회피형 금리 하락일 수 있어 금리 하락을 우호로만 보기 어렵다", used, stress=True))
        elif growth == "우호" and spreads == "우호":
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "동반 개선",
                                 "10년물 하락·경기 우호·신용스프레드 안정 · 물가·정책 완화형 금리 하락에 가깝다", used, support=True))
        else:
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "부분 확인",
                                 f"10년물 하락 · 경기 {growth} · 신용스프레드 {spreads}", used))
    elif ten == "상승":
        if spreads == "비우호":
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "동반 악화",
                                 "10년물 상승과 신용스프레드 비우호 동반 · 자금조달 비용 부담", used, stress=True))
        elif growth == "우호":
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "상충",
                                 "10년물 상승(부담)과 경기 우호 · 성장 기대형 금리 상승일 수 있다", used))
        else:
            checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "부분 확인", f"10년물 상승 · 경기 {growth} · 신용스프레드 {spreads}", used))
    else:
        checks.append(_check("rates-growth-credit", "금리 × 경기 × 신용스프레드", "부분 확인", f"10년물 보합 · 경기 {growth} · 신용스프레드 {spreads}", used))

    # ② 물가 × 고용 × 통화정책
    used = ["cpi", "ismPrices", "oil", "employment", "claims", "fomc", "fedwatch"]
    inflation, policy = A["물가"]["state"], G["정책금리 경로"]["state"]
    title = "물가 × 고용 × 통화정책"
    if "판단 유보" in (inflation, jobs, policy):
        checks.append(_check("inflation-jobs-policy", title, "자료 부족", f"물가 {inflation} · 고용 {jobs} · 정책 {policy}", used))
    elif policy == "비우호" and jobs == "비우호":
        checks.append(_check("inflation-jobs-policy", title, "상충", "고용 비우호인데 정책금리 경로는 긴축 · 정책 과잉 긴축 위험", used, stress=True))
    elif policy == "비우호" and inflation == "우호":
        checks.append(_check("inflation-jobs-policy", title, "상충", "물가 압력은 완화(우호)인데 정책금리 경로는 긴축 · 정책이 물가 둔화를 아직 반영하지 않음", used))
    elif policy == "비우호" and inflation == "비우호":
        checks.append(_check("inflation-jobs-policy", title, "동반 악화", f"물가 비우호·고용 {jobs}이 긴축을 뒷받침 · 긴축 장기화 부담", used, stress=jobs != "비우호"))
    elif policy == "우호" and inflation == "비우호":
        checks.append(_check("inflation-jobs-policy", title, "상충", "물가 부담 속 정책 완화 기대 · 물가 재가속 시 기대 후퇴 위험", used))
    elif policy == "우호":
        checks.append(_check("inflation-jobs-policy", title, "동반 개선", f"정책 완화 쪽 · 물가 {inflation} · 고용 {jobs}", used, support=True))
    else:
        checks.append(_check("inflation-jobs-policy", title, "부분 확인", f"물가 {inflation} · 고용 {jobs} · 정책 {policy}"
                             + (" · 물가 안에서 상충" if A["물가"]["conflicted"] else ""), used))

    # ③ ISM 신규 주문 × 고객 재고 × 제조업체 재고
    used = ["ism", "ismCustomerInv", "ismInventories"]
    title = "ISM 신규 주문 × 고객 재고 × 제조업체 재고"
    no, ci, inv = (I[k]["current"]["value"] if I[k]["current"] and I[k]["status"] == "정상" else None for k in ("ism", "ismCustomerInv", "ismInventories"))
    ch = lambda k: next((c.get("change") for c in I[k]["changes"] if c["window"] == "1개월"), None)
    if no is None or ci is None:
        checks.append(_check("ism-inventory", title, "자료 부족", "신규 주문·고객 재고 없음", used))
    else:
        notes = []
        if inv is not None:
            notes.append(f"신규 주문−제조업체 재고 {signed(no - inv)}pt")
            if ch("ism") is not None and ch("ismInventories") is not None and ch("ismInventories") > 0 and ch("ism") < 0:
                notes.append("제조업체 재고는 늘고 주문은 줄어 재고 부담 신호")
        if no >= 50 and ci < 50:
            checks.append(_check("ism-inventory", title, "동반 개선", f"신규 주문 {no:.1f}(확장)·고객 재고 {ci:.1f}(부족) · 재고 보충 수요 가능", used, support=True, notes=notes))
        elif no < 50 and ci >= 50:
            checks.append(_check("ism-inventory", title, "동반 악화", f"신규 주문 {no:.1f}(위축)·고객 재고 {ci:.1f}(과다) · 생산 조정 위험", used, stress=True, notes=notes))
        elif no >= 50:
            checks.append(_check("ism-inventory", title, "상충", f"신규 주문 {no:.1f}은 확장이나 고객 재고 {ci:.1f}가 50 이상(과다)", used, notes=notes))
        else:
            checks.append(_check("ism-inventory", title, "상충", f"고객 재고 {ci:.1f}는 부족하나 신규 주문 {no:.1f}은 위축", used, notes=notes))
        if any("재고 부담" in n for n in notes) and checks[-1]["status"] == "동반 개선":
            checks[-1]["status"] = "상충"
            checks[-1]["support"] = False

    # ④ 국채금리 × 회사채 스프레드 × 회사채 유통수익률
    used = ["ust10y", "gz", "hyOas"]
    title = "국채금리 × 회사채 스프레드 × 회사채 유통수익률"
    gz, hy = rule_direction(I["gz"]), rule_direction(I["hyOas"])
    notes = ["회사채 유통수익률 자료 미연결 · 국채 방향과 스프레드 방향으로 대리",
             "방향은 승인 임계값 판정 기준 · 기간이 다름: 10년물 20거래일(일간)·GZ 3개월(월간)·하이일드 1주(수기)"]
    known = [d for d in (gz, hy) if d in ("상승", "하락", "보합")]
    if ten == "미확인" or not known:
        checks.append(_check("treasury-corporate", title, "자료 부족", "10년물 또는 스프레드 방향 없음", used, notes=notes))
    else:
        if "상승" in known and "하락" in known:
            checks.append(_check("treasury-corporate", title, "상충", f"스프레드 방향 엇갈림(GZ {gz}·하이일드 {hy})", used, notes=notes))
        else:
            sp = "상승" if "상승" in known else "하락" if "하락" in known else "보합"
            if ten == "하락" and sp == "상승":
                checks.append(_check("treasury-corporate", title, "상충", "국채금리 하락·스프레드 확대 · 안전자산 선호(국채 강세·회사채 약세)", used, stress=True, notes=notes))
            elif ten == "상승" and sp == "상승":
                checks.append(_check("treasury-corporate", title, "동반 악화", "국채금리 상승·스프레드 확대 · 회사채 조달금리 상승", used, stress=True, notes=notes))
            elif ten == "하락" and sp == "하락":
                checks.append(_check("treasury-corporate", title, "동반 개선", "국채금리 하락·스프레드 축소 · 회사채 조달 여건 개선", used, support=True, notes=notes))
            elif ten == "상승" and sp == "하락":
                checks.append(_check("treasury-corporate", title, "상충", "국채금리 상승·스프레드 축소 · 성장 기대형(조달금리 방향은 불명)", used, notes=notes))
            else:
                checks.append(_check("treasury-corporate", title, "부분 확인", f"10년물 {ten} · 스프레드 {sp}", used, notes=notes))

    # ⑤ 유동성 × 금융 스트레스 × 주식시장
    used = ["dollar", "fsi", "vix", "sp500", "nasdaq"]
    title = "유동성 × 금융 스트레스 × 주식시장"
    liq, risk, price = A["유동성"]["state"], A["금융시장 위험"]["state"], G["가격 추세"]["state"]
    if "판단 유보" in (liq, risk, price):
        checks.append(_check("liquidity-stress-equity", title, "자료 부족", f"유동성 {liq} · 위험 {risk} · 가격 {price}", used))
    elif liq == "비우호" and risk == "비우호" and price == "비우호":
        checks.append(_check("liquidity-stress-equity", title, "동반 악화", "유동성·금융 위험·주가 추세 모두 비우호", used, stress=True))
    elif price == "비우호" and liq != "비우호" and risk != "비우호":
        checks.append(_check("liquidity-stress-equity", title, "상충", f"유동성 {liq}·위험 {risk}인데 주가 추세만 비우호 · 가격 주도 조정 가능", used))
    elif price == "우호" and (liq == "비우호" or risk == "비우호"):
        checks.append(_check("liquidity-stress-equity", title, "상충", f"주가 추세는 우호인데 유동성 {liq}·위험 {risk}", used))
    elif liq == "우호" and risk == "우호" and price == "우호":
        checks.append(_check("liquidity-stress-equity", title, "동반 개선", "유동성·금융 위험·주가 추세 모두 우호", used, support=True))
    else:
        checks.append(_check("liquidity-stress-equity", title, "부분 확인", f"유동성 {liq} · 위험 {risk}{'(내부 상충)' if A['금융시장 위험']['conflicted'] else ''} · 가격 {price}", used))

    # ⑥ 밸류에이션 × 금리 × 기업 이익추정치
    used = ["valuation", "real10y", "epsGrowth"]
    title = "밸류에이션 × 금리 × 기업 이익추정치"
    pe = I["valuation"]["effective"]
    real = rule_direction(I["real10y"])
    eps = I["epsGrowth"]["current"]["value"] if I["epsGrowth"]["current"] and I["epsGrowth"]["status"] == "정상" else None
    notes = ["이익추정치는 다음 해 EPS 증가율 하루 값 · 추정치 상·하향 추세는 미확보"]
    if pe == "미확인" or real == "미확인":
        checks.append(_check("valuation-rates-earnings", title, "자료 부족", "선행 P/E 또는 실질금리 방향 없음", used, notes=notes))
    elif pe == "우호" and real == "상승":
        checks.append(_check("valuation-rates-earnings", title, "상충", "P/E는 10년 평균 아래(완충)지만 실질금리 상승이 할인율 부담", used, notes=notes))
    elif pe == "우호" and real != "상승" and (eps is None or eps > 0):
        checks.append(_check("valuation-rates-earnings", title, "동반 개선", f"P/E 평균 아래 · 실질금리 {real}" + (f" · 이익 증가 전망 {signed(eps)}%" if eps is not None else ""), used, support=True, notes=notes))
    elif pe == "비우호" and real == "상승":
        checks.append(_check("valuation-rates-earnings", title, "동반 악화", "고평가와 실질금리 상승 동반", used, stress=True, notes=notes))
    elif pe == "비우호" and real == "하락" and eps is not None and eps > 0:
        checks.append(_check("valuation-rates-earnings", title, "상충", "고평가지만 실질금리 하락·이익 증가 전망이 지지", used, notes=notes))
    else:
        checks.append(_check("valuation-rates-earnings", title, "부분 확인", f"P/E {pe} · 실질금리 {real}", used, notes=notes))

    # ⑦ 유가 × ISM 신규 주문 (이전 '시장 국면 · 축별 여건'의 '수요 둔화형 유가 하락' 점검을 옮김)
    used = ["oil", "ism"]
    title = "유가 × ISM 신규 주문"
    oil_state = I["oil"]["effective"]
    orders = I["ism"]["current"]["value"] if I["ism"]["current"] and I["ism"]["status"] == "정상" else None
    if oil_state == "미확인" or orders is None:
        checks.append(_check("oil-demand", title, "자료 부족", f"유가 {oil_state} · 신규 주문 {'미확인' if orders is None else f'{orders:.1f}'}", used))
    elif oil_state == "우호" and orders < 50:
        checks.append(_check("oil-demand", title, "동반 악화", f"유가 하락이 신규 주문 {orders:.1f}(위축)와 함께 · 수요 둔화형 유가 하락", used, stress=True))
    elif oil_state == "우호":
        checks.append(_check("oil-demand", title, "동반 개선", f"유가 하락 · 신규 주문 {orders:.1f}(확장) · 수요 둔화 없이 원가 부담 완화", used, support=True))
    elif oil_state == "비우호" and orders >= 50:
        checks.append(_check("oil-demand", title, "상충", f"유가 상승 · 신규 주문 {orders:.1f}(확장) · 수요 주도 유가 상승이면 원가 부담과 경기 지지 공존", used))
    else:
        checks.append(_check("oil-demand", title, "부분 확인", f"유가 {oil_state} · 신규 주문 {orders:.1f}", used))
    return checks


# ── 6. 가격 모멘텀과 국면 ──────────────────────────────────────────────────

def momentum(I):
    def from_indicator(ind):
        if ind["status"] != "정상":
            return None
        changes = {c["window"]: c.get("change") for c in ind["changes"]}
        week, month = changes.get("1주"), changes.get("1개월")
        if week is None or month is None:
            return None
        d1m = "상승" if round(month, 1) > 0 else "하락" if round(month, 1) < 0 else "보합"
        d1w = "상승" if round(week, 1) > 0 else "하락" if round(week, 1) < 0 else "보합"
        speed = ind["pace"]
        if d1m == "상승":
            label = "상승 둔화" if d1w == "하락" or speed == "둔화" else "상승 가속" if speed == "가속" and d1w == "상승" else "상승 유지"
        elif d1m == "하락":
            label = "하락 둔화" if d1w == "상승" or speed == "둔화" else "하락 가속" if speed == "가속" and d1w == "하락" else "하락 유지"
        else:
            label = "보합"
        return {"label": label, "source": ind["id"], "week": week, "month": month, "asOf": ind["asOf"], "speedText": ind.get("speedText", "")}
    found = from_indicator(I["sp500"])
    if found:
        found["note"] = "S&P 500 기록 기준"
        return found
    found = from_indicator(I["nasdaq"])
    if found:
        found["note"] = "S&P 500 기록이 1개월치 미만이라 나스닥 종합으로 대리(자동 · 이용 조건 확인 필요)"
        return found
    return {"label": "미확인", "source": None, "note": "S&P 500 기록·나스닥 모두 1주·1개월 비교 불가"}


def ma_position(I):
    """S&P 500 50·200일선 위치. 주가 추세 확인에만 쓴다."""
    sp = I["sp500"]
    extra = sp.get("_position") or {}
    if sp["status"] != "정상" or not isinstance(extra.get("below50"), bool) or not isinstance(extra.get("below200"), bool):
        return {"above50": None, "above200": None, "maDay": None, "asOf": None}
    return {"above50": not extra["below50"], "above200": not extra["below200"], "maDay": extra.get("maDay"), "asOf": sp["asOf"]}


def price_trend(mom, ma):
    """C 주가 추세: 상승·반등·횡보·하락·미확인. 1개월 방향이 1차, 이평은 상승/반등·하락/횡보 구분에만."""
    if mom["label"] == "미확인":
        return "미확인", "가격 모멘텀 없음"
    month = round(mom["month"], 1)
    if month > 0:
        if ma["above50"] and ma["above200"]:
            return "상승", "1개월 상승 · 50·200일선 위"
        return "반등", "1개월 상승 · " + ("이평 위치 미확인" if ma["above50"] is None else "50·200일선 중 아래 있음")
    if month < 0:
        if ma["above50"]:
            return "횡보", "1개월 하락이지만 50일선 위"
        return "하락", "1개월 하락 · " + ("이평 위치 미확인" if ma["above50"] is None else "50일선 아래")
    return "횡보", "1개월 보합"


def find_causes(results, groups, checks, rules, trend, prior_causes):
    """시장 부담(하락) 원인 8종과 해소 상태."""
    I = {r["id"]: r for r in results}
    C = {c["id"]: c for c in checks}
    out = []
    for item in rules["causes"]["items"]:
        reps = [I[i] for g in item["groups"] for i in groups[g]["representatives"]]
        known = [r for r in reps if r["environment"] != "미확인"]
        negative = [r for r in reps if r["environment"] == "부정"]
        stress = [C[c] for c in item["checks"] if c in C and C[c]["stress"]]
        status = "해당" if negative or stress else "해당 없음" if known else "원인 미확인"
        resolution = why = None
        if status == "해당":
            dirs = [r["direction"] for r in negative]
            if not negative:
                resolution, why = "미해소", "부정 지표는 없지만 교차 검증 스트레스 지속"
            elif all(d == "미확인" for d in dirs):
                resolution, why = "미확인", "부정 지표의 최근 방향 자료 없음"
            elif "악화" in dirs and "개선" in dirs:
                resolution, why = "미해소", "부정 지표 방향 엇갈림"
            elif "악화" in dirs:
                resolution, why = "악화", "부정 지표가 더 나빠지는 중"
            elif all(d == "개선" for d in dirs if d != "미확인"):
                resolution, why = (("미해소", "방향은 개선이나 교차 검증 스트레스 지속") if stress
                                   else ("일부 해소", "부정 지표가 개선 중(환경은 아직 부정)"))
            else:
                resolution, why = "미해소", "부정 지표 방향 유지"
        elif status == "해당 없음" and item["id"] in (prior_causes or []):
            resolution, why = "해소", "최근 30일 저장 판단에서 원인이었으나 지금은 부정 지표·스트레스 없음"
        out.append({
            "id": item["id"], "label": item["label"], "status": status,
            "role": ("하락 원인" if trend == "하락" else "부담 요인") if status == "해당" else None,
            "resolution": resolution, "resolutionReason": why,
            "evidence": [{"id": r["id"], "label": r["label"], "environment": r["environment"], "direction": r["direction"],
                          "directionBasis": r.get("directionBasis"), "basis": r["basis"].split(" — ")[0], "asOf": r["asOf"]} for r in negative],
            "checks": [{"id": c["id"], "title": c["title"], "status": c["status"], "text": c["text"]} for c in stress],
            "indicators": [{"id": r["id"], "asOf": r["asOf"], "environment": r["environment"], "direction": r["direction"]} for r in reps],
        })
    return out


def separate(areas, checks, causes, rules, trend, trend_note):
    """A 매크로 환경 · B 매크로 방향 · C 주가 추세와 괴리."""
    env_of = lambda a: areas[a]["environment"]
    credit, risk, growth, jobs = (env_of(a) for a in ("신용 및 기업 자금조달", "금융시장 위험", "경기", "고용"))
    stress = []
    if credit == "부정":
        stress.append("신용 및 기업 자금조달 환경 부정")
    if risk == "부정":
        stress.append("금융시장 위험 환경 부정")
    if growth == "부정" and jobs == "부정":
        stress.append("경기·고용 함께 부정")
    stress += [f"교차 검증: {c['title']}" for c in checks if c["stress"]]
    if stress:
        env, env_why = "비우호", " · ".join(stress)
    elif (credit == "미확인" and risk == "미확인") or (growth == "미확인" and jobs == "미확인"):
        env, env_why = "미확인", "신용·위험 또는 경기·고용 영역 자료 부족"
    elif credit != "부정" and "긍정" in (growth, jobs):
        env, env_why = "우호", f"신용 {credit} · 경기 {growth} · 고용 {jobs} · 스트레스 없음"
    else:
        env, env_why = "중립", f"신용 {credit} · 위험 {risk} · 경기 {growth} · 고용 {jobs}"
    macro = rules["separation"]["macroAreas"]
    improving = [a for a in macro if areas[a]["direction"] == "개선"]
    worsening = [a for a in macro if areas[a]["direction"] == "악화"]
    known = [a for a in macro if areas[a]["direction"] != "미확인"]
    active = [c for c in causes if c["status"] == "해당"]
    listing = f"개선 {'·'.join(improving) or '없음'} / 악화 {'·'.join(worsening) or '없음'}"
    if not known:
        direction, dir_why = "미확인", "영역 방향 자료 없음"
    elif improving and not worsening:
        direction, dir_why = "개선", listing
    elif worsening and not improving:
        direction, dir_why = "악화", listing
    elif not improving and not worsening:
        direction, dir_why = "유지", "개선·악화 영역 없음"
    else:
        res = [c["resolution"] for c in active]
        bad = [c["label"] for c in active if c["resolution"] == "악화"]
        if bad:
            direction, dir_why = "악화", f"엇갈림({listing}) · 악화 중인 원인 {'·'.join(bad)}"
        elif active and all(r in ("해소", "일부 해소") for r in res):
            direction, dir_why = "개선", f"엇갈림({listing}) · 원인 모두 해소 중"
        else:
            direction, dir_why = "유지", f"엇갈림({listing})"
    divergences = []
    if (env == "우호" or direction == "개선") and trend == "하락":
        divergences.append({"id": "macro-up-price-down", "label": "매크로 개선·주가 하락",
                            "text": f"매크로 환경 {env}·방향 {direction}인데 주가 추세 하락 · 가격이 매크로보다 늦거나 다른 요인(수급·밸류에이션) 가능"})
    if (env == "비우호" or direction == "악화") and trend in ("상승", "반등"):
        divergences.append({"id": "macro-down-price-up", "label": "매크로 악화·주가 상승",
                            "text": f"매크로 환경 {env}·방향 {direction}인데 주가 추세 {trend} · 매크로 확인 없는 가격 반등"})
    return {"environment": env, "environmentReason": env_why, "direction": direction, "directionReason": dir_why,
            "trend": trend, "trendReason": trend_note, "divergences": divergences, "stressSources": stress,
            "areaDirections": {a: areas[a]["direction"] for a in macro}}


UP_FAMILY = ("상승 가속", "상승 둔화", "상승 추세 전환")
RECOVERY = ("반등 초기", "바닥 탐색", "하락 둔화", "상승 추세 전환")
FALLING = ("하락 초기", "하락 심화", "하락 둔화")
BEFORE_TURN = ("반등 초기", "바닥 탐색", "하락 둔화")  # 상승 추세 전환으로 넘어갈 수 있는 직전 국면


def decide_phase(sep, mom_label, previous, ma):
    """국면 결정(순수 함수). 반환: (국면, 근거 목록, 반등 성격). 50·200일선은 필수 아님."""
    env, direction, trend = sep["environment"], sep["direction"], sep["trend"]
    missing = []
    if trend == "미확인":
        missing.append("주가 추세(가격 모멘텀)")
    if env == "미확인":
        missing.append("매크로 환경(신용·위험·경기·고용)")
    if missing:
        return "판단 유보", [f"필수 입력 없음: {'·'.join(missing)}"], None
    side = lambda v: "미확인" if v is None else "위" if v else "아래"
    why = [f"매크로 환경 {env}", f"매크로 방향 {direction}", f"주가 추세 {trend}(모멘텀 {mom_label})",
           f"참고 이평 50일선 {side(ma['above50'])}·200일선 {side(ma['above200'])}"]
    not_bad, not_worse = env != "비우호", direction != "악화"
    if trend == "상승":
        if previous in BEFORE_TURN and not_bad and not_worse:
            return "상승 추세 전환", why + [f"직전 {previous} 뒤 주가·매크로 확인"], None
        if mom_label == "상승 가속" and not_bad and not_worse:
            return "상승 가속", why, None
        return "상승 둔화", why, None
    if trend == "반등":
        kind = "중기 추세 전환 후보" if direction == "개선" and not_bad else "단기 기술적 반등"
        return "반등 초기", why + [kind], kind
    if trend == "횡보":
        if previous in UP_FAMILY:
            return "상승 둔화", why, None
        if direction == "개선":
            return "바닥 탐색", why + ["가격 정체 속 매크로 방향 개선"], None
        if ma["above200"]:
            return "상승 둔화", why, None
        return "하락 둔화", why, None
    if previous in UP_FAMILY or ma["above200"] is True:
        return "하락 초기", why + ["상승 국면 또는 200일선 위에서 하락 전환"], None
    if mom_label == "하락 가속":
        return "하락 심화", why, None
    if direction == "개선" and mom_label in ("하락 둔화", "하락 유지"):
        return "바닥 탐색", why + ["가격 하락 중 매크로 방향 개선(선행 신호)"], None
    if mom_label == "하락 둔화":
        return "하락 둔화", why + ["가격 하락 속도 둔화 · 매크로 방향 개선 미확인"], None
    if direction == "악화" or env == "비우호":
        return "하락 심화", why, None
    if previous in FALLING:
        return previous, why + [f"직전 {previous} 유지"], None
    return "하락 초기", why, None


def build_flags(sep, ma, mom, causes, areas, previous):
    m = mom["label"]
    known = m != "미확인"
    env, direction, trend = sep["environment"], sep["direction"], sep["trend"]
    opt = lambda ok, value: value if ok else None
    credit, risk = areas["신용 및 기업 자금조달"]["environment"], areas["금융시장 위험"]["environment"]
    causes_known = any(c["status"] != "원인 미확인" for c in causes)
    return {
        "momUp": opt(known, m.startswith("상승")), "momDown": opt(known, m.startswith("하락")),
        "momAccelDown": opt(known, m == "하락 가속"), "momAccelUp": opt(known, m == "상승 가속"),
        "momImproving": opt(known, m not in ("하락 가속", "하락 유지")),
        "priceUp": opt(trend != "미확인", trend == "상승"), "priceRebounding": opt(trend != "미확인", trend in ("반등", "상승")),
        "above50": ma["above50"], "above200": ma["above200"],
        "below50": None if ma["above50"] is None else not ma["above50"],
        "below200": None if ma["above200"] is None else not ma["above200"],
        "macroGood": opt(env != "미확인", env == "우호"), "macroBad": opt(env != "미확인", env == "비우호"),
        "macroNotBad": opt(env != "미확인", env != "비우호"),
        "macroImproving": opt(direction != "미확인", direction == "개선"),
        "macroWorsening": opt(direction != "미확인", direction == "악화"),
        "macroNotWorsening": opt(direction != "미확인", direction != "악화"),
        "creditNotBad": opt(credit != "미확인", credit != "부정"), "riskNotBad": opt(risk != "미확인", risk != "부정"),
        "noWorseningCause": opt(causes_known, not any(c["resolution"] == "악화" for c in causes)),
        "prevRecovery": None if previous is None else previous in BEFORE_TURN,
    }


def evaluate_conditions(items, flags):
    out = []
    for item in items:
        values = [flags.get(k) for k in item["all"]]
        met = None if any(v is None for v in values) else all(values)
        out.append({"text": item["text"], "met": met, "flags": item["all"]})
    return out


def find_turns(results, past):
    """새로 개선·악화된 지표: 짧은 구간 방향 전환 + 1주 전 저장 판단 대비 방향 전환."""
    improved, worsened = [], []
    for r in results:
        ref = {"id": r["id"], "label": r["label"], "area": r["area"], "asOf": r["asOf"], "role": r["role"]}
        if r.get("turn") == "새로 개선":
            improved.append({**ref, "basis": f"짧은 구간 개선 · 방향 구간은 {r['direction']}", "source": "구간 비교"})
        elif r.get("turn") == "새로 악화":
            worsened.append({**ref, "basis": f"짧은 구간 악화 · 방향 구간은 {r['direction']}", "source": "구간 비교"})
        before = (past or {}).get("directions", {}).get(r["id"])
        if before and before != r["direction"] and r["direction"] in ("개선", "악화") and r["id"] not in [x["id"] for x in improved + worsened]:
            item = {**ref, "basis": f"{past.get('date')} 판단 {before} → {r['direction']}", "source": "저장 판단 비교"}
            (improved if r["direction"] == "개선" else worsened).append(item)
    return {"improved": improved, "worsened": worsened}


# ── 7. 종합 ───────────────────────────────────────────────────────────────

def build_comment(result):
    """핵심 코멘트 자동 생성 · 각 줄에 사용한 지표·기준일(refs)을 남긴다."""
    phase, sep, mom = result["phase"], result["separation"], result["phase"]["momentum"]
    causes = result["causes"]
    lines = []

    def add(key, title, text, refs):
        lines.append({"key": key, "title": title, "text": text, "refs": [r for r in refs if r.get("id")]})

    if mom.get("week") is not None:
        source = "S&P 500" if mom.get("source") == "sp500" else "나스닥(대리)"
        price = f"{source} 1주 {signed(mom['week'], 1)}%·1개월 {signed(mom['month'], 1)}%, {mom['label']}"
    else:
        price = "가격 모멘텀 미확인"
    text = (f"{phase['state']}" + (f"({phase['rebound']})" if phase.get("rebound") else "") +
            f" · 매크로 환경 {sep['environment']} · 매크로 방향 {sep['direction']} · 주가 추세 {sep['trend']}({price})")
    if sep["divergences"]:
        text += " · 괴리: " + " / ".join(d["label"] for d in sep["divergences"])
    add("phase", "현재 시장 국면", text, [{"id": mom.get("source"), "asOf": mom.get("asOf")}])

    active = [c for c in causes if c["status"] == "해당"]
    role = "하락 원인" if sep["trend"] == "하락" else "부담 요인"
    parts = []
    refs = []
    for c in active:
        ev = "·".join(e["basis"] for e in c["evidence"][:2]) or "·".join(x["title"] for x in c["checks"])
        parts.append(f"{c['label']}({ev})")
        refs += [{"id": e["id"], "asOf": e["asOf"]} for e in c["evidence"]]
    support = [a for a, v in result["areas"].items() if v["environment"] == "긍정"]
    unknown = [c["label"] for c in causes if c["status"] == "원인 미확인"]
    text = (f"{role}: " + ("; ".join(parts) if parts else "뚜렷한 부정 요인 없음") +
            (f" · 완충 요인: {'·'.join(support)} 영역 긍정" if support else "") +
            (f" · 원인 미확인: {'·'.join(unknown)}" if unknown else ""))
    add("causes", "주요 원인", text, refs)

    res = [f"{c['label']} {c['resolution']}" for c in causes if c["resolution"]]
    add("resolution", "기존 위험 요인의 해소 여부",
        ("; ".join(res) if res else "판단할 원인 없음") + " (부정 지표의 최근 방향 기준)",
        [{"id": i["id"], "asOf": i["asOf"]} for c in active for i in c["indicators"]])

    turns = {k: [x for x in v if x["role"] == "대표"] for k, v in result["turns"].items()}
    lead = [r for r in result["indicators"] if r["leading"]]
    fmt = lambda items: "·".join(x["label"] for x in items[:5]) or "없음"
    add("turns", "새롭게 개선·악화된 지표",
        f"새로 개선: {fmt(turns['improved'])} / 새로 악화: {fmt(turns['worsened'])}(대표 지표 · 보조 지표는 지표별 분석 참고)" +
        (f" · 반등 선행 신호 후보(환경 부정·방향 개선): {fmt(lead)}" if lead else " · 반등 선행 신호 후보 없음"),
        [{"id": x["id"], "asOf": x["asOf"]} for x in turns["improved"] + turns["worsened"] + lead])

    def cond_text(items, word_met="충족", word_unmet="미충족"):
        unmet = [c["text"] for c in items if c["met"] is False]
        unknown = [c["text"] for c in items if c["met"] is None]
        met = [c["text"] for c in items if c["met"]]
        return (f"{word_unmet} {len(unmet)}개: " + ("; ".join(unmet) if unmet else "없음") +
                (f" · {word_met}: {'; '.join(met)}" if met else "") + (f" · 미확인: {'; '.join(unknown)}" if unknown else ""))
    cond = result["conditions"]
    add("rebound", "반등 확인 조건", cond_text(cond["rebound"]), [])
    add("trend", "추세 전환 확인 조건", cond_text(cond["trend"]), [])
    invalid = cond["invalidation"]
    happened = [c["text"] for c in invalid if c["met"]]
    add("invalidation", "현재 판단의 반증 조건",
        ("; ".join(c["text"] for c in invalid) or "없음") + (f" · 현재 발생: {'; '.join(happened)}" if happened else " · 현재 미발생"), [])
    infl, cycle = result.get("inflationTurn"), result.get("manufacturingCycle")
    if infl:
        add("inflationTurn", "물가 변곡(별도 진단 · 국면 미반영)", infl["summary"],
            [{"id": i, "asOf": month_day(infl["asOf"])} for i in ("cpiHeadline", "cpi")] if infl.get("asOf") else [])
    if cycle:
        add("manufacturingCycle", "제조업 주문·재고 사이클(별도 진단 · 국면 미반영)", cycle["summary"],
            [{"id": i, "asOf": month_day(cycle["asOf"])} for i in ("ism", "ismCustomerInv")] if cycle.get("asOf") else [])
    return lines


# ── 7-2. 별도 진단: 물가 변곡·제조업 주문·재고 사이클 ─────────────────────────
# 영역·그룹·교차 검증·국면·반등 조건에 넣지 않는다(CPI·ISM은 이미 물가·경기 영역에 반영 · 중복 반영 방지).
# 비교는 부호·크기 비교(표시 정밀도 소수 첫째 자리)와 확산지수 기준선 50만 쓴다 · 새 임계값·점수·확률 없음.

def ym_add(month, k):
    total = int(month[:4]) * 12 + int(month[5:7]) - 1 + k
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def monthly_map(points):
    return {p[0]: float(p[1]) for p in points or []
            if isinstance(p, (list, tuple)) and len(p) == 2 and isinstance(p[0], str)
            and re.fullmatch(r"\d{4}-\d{2}", p[0]) and finite(p[1]) and p[1] > 0}


def rate_row(idx, nsa, month, gap):
    """한 달의 전월비·3개월 연율·직전 3개월 연율·전년비·3개월 전 전년비(%) · 자료가 모자라면 None."""
    def ratio(a, b):
        return a / b if a is not None and b else None
    def pct(r, power=1):
        return None if r is None else round((r ** power - 1) * 100, 2)
    i, n = idx.get, nsa.get
    return {"month": month,
            "mom": pct(ratio(i(month), i(ym_add(month, -1)))),
            "ann3": pct(ratio(i(month), i(ym_add(month, -gap))), 12 / gap),
            "ann3Prev": pct(ratio(i(ym_add(month, -gap)), i(ym_add(month, -2 * gap))), 12 / gap),
            "yoy": pct(ratio(n(month), n(ym_add(month, -12)))),
            "yoyPrev": pct(ratio(n(ym_add(month, -gap)), n(ym_add(month, -12 - gap))))}


def compare_sign(now, before):
    if now is None or before is None:
        return None
    diff = round(now, 1) - round(before, 1)
    return 0 if abs(diff) < 0.05 else (1 if diff > 0 else -1)


def trend_of(row):
    """3개월 연율(직전 3개월 대비)과 전년비(3개월 전 대비)가 함께 낮아지면 둔화, 함께 높아지면 재가속."""
    a, b = compare_sign(row["ann3"], row["ann3Prev"]), compare_sign(row["yoy"], row["yoyPrev"])
    if a is None or b is None:
        return "미확인"
    if a < 0 and b < 0:
        return "둔화"
    if a > 0 and b > 0:
        return "재가속"
    return "유지" if a == 0 and b == 0 else "혼재"


def inflection_of(row):
    """3개월 연율의 부호·크기를 직전 3개월과 비교 · 상승세 둔화·하락 전환·재상승을 구분."""
    now, before = row["ann3"], row["ann3Prev"]
    if now is None or before is None:
        return "미확인"
    now, before = round(now, 1), round(before, 1)
    if now < 0 <= before:
        return "하락 전환"
    if now > 0 >= before:
        return "재상승"
    if now > 0 and before > 0:
        return "상승세 둔화" if now < before else "상승 가속" if now > before else "상승 지속"
    if now < 0 and before < 0:
        return "하락세 완화" if now > before else "하락 지속"
    return "보합"


DOWN_TURN, UP_TURN = ("상승세 둔화", "하락 전환"), ("재상승", "상승 가속")


def spot_monthly(points, asof):
    """일간 현물가격 → 월평균(진행 중인 달과 관측 10일 미만인 달 제외)."""
    buckets = {}
    for day, value in points:
        buckets.setdefault(day[:7], []).append(value)
    current = asof.isoformat()[:7]
    return {m: round(sum(v) / len(v), 4) for m, v in buckets.items() if m < current and len(v) >= 10}


def inflation_turn(inputs, rules, asof, I, areas):
    spec = rules["diagnostics"]["inflationTurn"]
    gap = spec["compareMonths"]
    credit = inputs.get("credit") or {}
    detail = credit.get("cpiDetail") or {}
    series, by_key = [], {}
    for meta in spec["series"]:
        key, kind = meta["key"], meta["kind"]
        if kind == "cpi":
            row = next((s for s in detail.get("series") or [] if s.get("key") == key), None) or {}
            idx = monthly_map(row.get("index"))
            nsa = monthly_map(row.get("indexNsa")) or (idx if row.get("seasonallyAdjusted") is False else {})
            weight = (row.get("weight") or {}).get("value")
            source = {"label": f"BLS CPI {row.get('id') or ''}".strip(), "url": detail.get("sourceUrl")}
            adjusted = row.get("seasonallyAdjusted")
        else:
            points, src = credit_series(credit, key)
            idx = nsa = spot_monthly(points, asof)
            weight, source, adjusted = None, src, None
        rows = [rate_row(idx, nsa, m, gap) for m in sorted(idx)]
        rows = [r for r in rows if r["mom"] is not None or r["yoy"] is not None]
        for r in rows:
            r["trend"], r["inflection"] = trend_of(r), inflection_of(r)
            if finite(weight):
                r["contribMom"] = round(weight / 100 * r["mom"], 3) if r["mom"] is not None else None
                r["contribAnn3"] = round(weight / 100 * r["ann3"], 2) if r["ann3"] is not None else None
        last = dict(rows[-1]) if rows else None
        for r in rows:  # 직전 비교값은 앞선 달의 값으로 알 수 있어 월별 계열에서는 덜어낸다(최근 달 latest에만 유지)
            r.pop("ann3Prev", None), r.pop("yoyPrev", None)
        age = (asof - to_day(month_day(last["month"]))).days if last else None
        status = "미확인" if not last else "오래됨" if age > spec["staleDays"] else "정상"
        item = {"key": key, "label": meta["label"], "kind": kind, "group": meta["group"], "seasonallyAdjusted": adjusted,
                "status": status, "asOf": last["month"] if last else None, "weight": weight if finite(weight) else None,
                "latest": last, "trend": last["trend"] if last and status == "정상" else "미확인",
                "inflection": last["inflection"] if last and status == "정상" else "미확인",
                "source": source, "months": rows}
        series.append(item)
        by_key[key] = item

    def group_turn(keys):
        states = [by_key[k]["inflection"] for k in keys if k in by_key and by_key[k]["inflection"] != "미확인"]
        if not states:
            return "미확인", []
        down, up = [s for s in states if s in DOWN_TURN], [s for s in states if s in UP_TURN]
        state = "혼재" if down and up else "하방 변곡" if down else "상방 변곡" if up else "변곡 없음"
        return state, [f"{by_key[k]['label']} {by_key[k]['inflection']}" for k in keys if k in by_key and by_key[k]["inflection"] != "미확인"]

    core_keys = spec["coreKeys"]
    trends = [by_key[k]["trend"] for k in core_keys if k in by_key]
    if len(trends) != len(core_keys) or "미확인" in trends:
        disinfl, reaccel = None, None
    else:
        disinfl, reaccel = all(t == "둔화" for t in trends), all(t == "재가속" for t in trends)
    shelter = by_key.get(spec["shelterKey"], {}).get("trend", "미확인")
    refined, refined_parts = group_turn(spec["turnGroups"]["refined"])
    it, it_parts = group_turn(spec["turnGroups"]["it"])

    fed = ((inputs.get("equity") or {}).get("market") or {}).get("fedwatch") or {}
    fed_ok = I.get("fedwatch", {}).get("status") == "정상" and finite(fed.get("hikeProb")) and finite(fed.get("prevHikeProb"))
    if fed_ok:
        diff = round(fed["hikeProb"] - fed["prevHikeProb"], 1)
        policy = "인상 기대 약화" if diff < 0 else "인상 기대 강화" if diff > 0 else "변화 없음"
        policy_basis = (f"FedWatch {fed.get('meeting')} 회의 인상 확률 {fed.get('prevAsOf')} {fed['prevHikeProb']:g}% → "
                        f"{fed.get('asOf')} {fed['hikeProb']:g}%(수기 확인값)")
    else:
        policy, policy_basis = "미확인", "FedWatch 수기 확인값이 없거나 오래됨(직전 확인값 필요)"
    two = next((c for c in I.get("ust2y", {}).get("changes") or [] if c.get("window") == "1개월"), None)
    two_text = (f"보조: 미 국채 2년 1개월 {signed(two['change'], 0)}bp(판정 미사용)"
                if two and two.get("change") is not None and I["ust2y"].get("status") == "정상" else "보조: 미 국채 2년 1개월 변화 미확인")

    def both(a, b):
        return None if a is None or b is None else (a and b)
    cut_hint = both(disinfl, None if policy == "미확인" else policy == "인상 기대 약화")
    hike_hint = both(reaccel, None if policy == "미확인" else policy == "인상 기대 강화")
    conditions = [
        {"id": "coreSlowing", "text": "헤드라인·근원 CPI 동반 둔화(3개월 연율·전년비)", "met": disinfl,
         "basis": " · ".join(f"{by_key[k]['label']} {by_key[k]['trend']}" for k in core_keys if k in by_key)},
        {"id": "shelterSlowing", "text": "주거비 CPI 둔화", "met": None if shelter == "미확인" else shelter == "둔화", "basis": f"주거비 {shelter}"},
        {"id": "refinedItDown", "text": "정제유·IT 가격 하방 변곡(상승세 둔화·하락 전환)",
         "met": None if refined == it == "미확인" else (refined == "하방 변곡" or it == "하방 변곡"),
         "basis": f"정제유 {refined} · IT {it}"},
        {"id": "refinedItUp", "text": "정제유·IT 가격 재상승", "met": None if refined == it == "미확인" else (refined == "상방 변곡" or it == "상방 변곡"),
         "basis": f"정제유 {refined} · IT {it}"},
        {"id": "hikeEasing", "text": "물가 둔화에 따른 금리 인상 기대 약화", "met": cut_hint, "basis": policy_basis},
        {"id": "hikeRising", "text": "물가 재가속에 따른 금리 인상 기대 강화", "met": hike_hint, "basis": policy_basis},
    ]
    if cut_hint:
        candidate = "반등 초기 신호 후보"
    elif hike_hint:
        candidate = "하락 초기 신호 후보"
    elif cut_hint is None and hike_hint is None:
        candidate = "미확인"
    else:
        candidate = "해당 없음"

    def area_text(name):
        a = areas.get(name) or {}
        return f"{name} 환경 {a.get('environment', '미확인')}·방향 {a.get('direction', '미확인')}"
    growth = [areas.get(n) or {} for n in spec["growthAreas"]]
    credit_areas = [areas.get(n) or {} for n in spec["creditAreas"]]
    watched = growth + credit_areas
    worse = [a for a in watched if a.get("environment") == "부정" or a.get("direction") == "악화"]
    known = all(a.get("environment") not in (None, "미확인") or a.get("direction") not in (None, "미확인") for a in watched)
    ip = (credit.get("industrialProduction") or {}).get("months") or {}
    ip_last = sorted(ip)[-1] if ip else None
    ip_text = f"산업생산 {ip_last} 전월비 {signed(ip[ip_last]['mom'])}%(연준 G.17 · 보조)" if ip_last else "산업생산 미확인"
    if worse:
        recession = "성장·신용 악화 동반"
    elif known:
        recession = "성장·신용 악화 동반 없음"
    else:
        recession = "미확인"
    recession_basis = " · ".join(area_text(n) for n in spec["growthAreas"] + spec["creditAreas"]) + " · " + ip_text
    if disinfl:
        recession_text = ("물가 둔화가 성장·신용 악화와 함께 나타나 경기 침체형 둔화일 수 있음" if worse else
                          "물가 둔화에 성장·신용 악화가 동반되지 않음" if known else "성장·신용 자료 부족으로 침체형 여부 미확인")
    else:
        recession_text = "현재 물가 동반 둔화 조합이 아님 · 성장·신용 상태는 참고용"

    head = by_key.get("headline", {}).get("latest") or {}
    as_of = by_key.get("headline", {}).get("asOf")
    fmt = lambda v: "미확인" if v is None else f"{signed(v)}%"
    summary = (f"{as_of or '미확인'} 헤드라인 CPI 전월비 {fmt(head.get('mom'))}·3개월 연율 {fmt(head.get('ann3'))}·전년비 {fmt(head.get('yoy'))}"
               f" · 헤드라인·근원 {'동반 둔화' if disinfl else '동반 재가속' if reaccel else '미확인' if disinfl is None else '동반 둔화 아님'}"
               f" · 주거비 {shelter} · 정제유 {refined} · IT {it} · 금리 기대 {policy} → {candidate}"
               + (f" · 침체형 둔화 점검: {recession_text}" if disinfl else ""))
    return {"version": rules["diagnostics"]["version"], "asOf": as_of,
            "notice": rules["diagnostics"]["notice"], "method": spec["method"],
            "weights": detail.get("weights"),
            "series": series, "groups": {"refined": {"state": refined, "items": refined_parts}, "it": {"state": it, "items": it_parts}},
            "policy": {"state": policy, "basis": policy_basis, "supplement": two_text},
            "conditions": conditions,
            "candidate": {"state": candidate, "text": spec["candidateText"].get(candidate, "")},
            "recessionCheck": {"state": recession, "text": recession_text, "basis": recession_basis, "applies": bool(disinfl)},
            "summary": summary}


def manufacturing_cycle(inputs, rules, asof):
    spec = rules["diagnostics"]["manufacturingCycle"]
    base, gap = spec["baseline"], spec["compareMonths"]
    history = (inputs.get("credit") or {}).get("ismHistory") or {}
    months = {m: v for m, v in (history.get("months") or {}).items() if isinstance(v, dict) and re.fullmatch(r"\d{4}-\d{2}", m)}
    rows = []
    for m in sorted(months):
        v = months[m]
        val = lambda k: float(v[k]) if finite(v.get(k)) else None
        orders, inv, cust = val("newOrders"), val("inventories"), val("customersInventories")
        before = months.get(ym_add(m, -gap)) or {}
        change = round(orders - before["newOrders"], 1) if orders is not None and finite(before.get("newOrders")) else None
        level = None if cust is None else "낮음" if cust < base else "높음" if cust > base else "기준선"
        trend = None if change is None else "회복" if change > 0 else "감소" if change < 0 else "보합"
        cycle = spec["cycles"].get(f"{level}|{trend}", "분류 보류") if level and trend else "미확인"
        rows.append({"month": m, "pmi": val("pmi"), "newOrders": orders, "production": val("production"),
                     "inventories": inv, "customersInventories": cust, "backlog": val("backlog"), "prices": val("prices"),
                     "spread": round(orders - inv, 1) if orders is not None and inv is not None else None,
                     "ordersChange": change, "inventoryLevel": level, "ordersTrend": trend, "cycle": cycle})
    last = rows[-1] if rows else None
    status = "미확인" if not last else ("오래됨" if (asof - to_day(month_day(last["month"]))).days > spec["staleDays"] else "정상")
    cycle = last["cycle"] if last and status == "정상" else "미확인"
    signal = spec["signalText"] if cycle == spec["signalCycle"] else None
    checks = []
    if last:
        def check(cid, text, value, ok):
            checks.append({"id": cid, "text": text, "value": value, "met": None if value is None else ok(value)})
        check("inventories", "제조업체 재고 50 미만(전월보다 재고 감소 응답 우세)", last["inventories"], lambda x: x < base)
        check("spread", "신규 주문 − 제조업체 재고 > 0", last["spread"], lambda x: x > 0)
        check("production", "생산 50 초과(생산 확장)", last["production"], lambda x: x > base)
        check("backlog", "수주잔고 50 초과(수주잔고 증가)", last["backlog"], lambda x: x > base)
    fmt = lambda v: "미확인" if v is None else f"{v:g}"
    summary = (f"{last['month']} 신규 주문 {fmt(last['newOrders'])}({gap}개월 {signed(last['ordersChange']) if last['ordersChange'] is not None else '미확인'}pt)"
               f" · 고객 재고 {fmt(last['customersInventories'])} · 제조업체 재고 {fmt(last['inventories'])}"
               f" · 신규 주문−재고 {fmt(last['spread'])} → {cycle}" + (f" · {signal}" if signal else "") + f" · {spec['caveat']}"
               if last else "ISM 자료 미확인")
    return {"version": rules["diagnostics"]["version"], "asOf": last["month"] if last else None, "status": status,
            "notice": rules["diagnostics"]["notice"], "method": spec["method"], "meanings": spec["meanings"],
            "source": {"label": history.get("source"), "url": history.get("sourceUrl")},
            "latest": {"cycle": cycle, "signal": signal, "checks": checks, "row": last},
            "months": rows, "caveat": spec["caveat"], "summary": summary}


def evaluate(inputs, rules, asof, previous=None, context=None):
    """판정 기준일 asof(date) 기준 종합 판단. previous는 직전 판정일의 국면, context는 저장 판단 비교용
    {"priorCauses": [원인 id], "past": {"date", "directions": {지표 id: 방향}}}."""
    asof = to_day(asof)
    context = context or {}
    results = [analyze_indicator(ind, inputs, rules, asof) for ind in rules["indicators"]]
    I = {r["id"]: r for r in results}
    sp_obs = observe(next(i for i in rules["indicators"] if i["id"] == "sp500"), inputs)
    I["sp500"]["_position"] = sp_obs.get("extra") or {}
    groups, areas = aggregate(results, rules)
    checks = cross_checks(I, groups, areas)
    mom = momentum(I)
    ma = ma_position(I)
    del I["sp500"]["_position"]
    trend, trend_note = price_trend(mom, ma)
    causes = find_causes(results, groups, checks, rules, trend, context.get("priorCauses"))
    sep = separate(areas, checks, causes, rules, trend, trend_note)
    state, why, rebound = decide_phase(sep, mom["label"], previous, ma)
    flags = build_flags(sep, ma, mom, causes, areas, previous)

    positives = [{"id": r["id"], "label": r["label"], "area": r["area"], "text": r["basis"].split(" — ")[0], "asOf": r["asOf"]}
                 for r in results if r["effective"] == "우호"]
    negatives = [{"id": r["id"], "label": r["label"], "area": r["area"], "text": r["basis"].split(" — ")[0], "asOf": r["asOf"]}
                 for r in results if r["effective"] == "비우호"]
    positives += [{"id": c["id"], "label": c["title"], "area": "교차 검증", "text": c["text"]} for c in checks if c["support"]]
    negatives += [{"id": c["id"], "label": c["title"], "area": "교차 검증", "text": c["text"]} for c in checks if c["stress"]]
    conflicts = [{"kind": "교차 검증", "id": c["id"], "title": c["title"], "text": c["text"]} for c in checks if c["status"] == "상충"]
    for name, g in groups.items():
        if g["conflicted"]:
            parts = [f"{I[i]['label']} {I[i]['effective']}" for i in g["representatives"] if I[i]["effective"] != "미확인"]
            conflicts.append({"kind": "같은 그룹 안 상충", "id": name, "title": f"{g['area']} · {name}", "text": " / ".join(parts)})
    for r in results:
        if r["role"] == "대표" and r["effective"] == "혼재":
            conflicts.append({"kind": "지표 내부 혼재", "id": r["id"], "title": r["label"], "text": r["basis"].split(" — ")[0]})
    for d in sep["divergences"]:
        conflicts.append({"kind": "매크로·주가 괴리", "id": d["id"], "title": d["label"], "text": d["text"]})

    counts = {s: sum(1 for r in results if r["status"] == s) for s in ("정상", "오래됨", "미확인", "미연결")}
    reps = [r for r in results if r["role"] == "대표"]
    coverage = {
        "indicators": len(results), "usable": counts["정상"], "byStatus": counts,
        "ratio": round(counts["정상"] / len(results) * 100),
        "representatives": len(reps), "representativesUsable": sum(1 for r in reps if r["effective"] != "미확인"),
        "representativeRatio": round(sum(1 for r in reps if r["effective"] != "미확인") / len(reps) * 100),
        "directionKnown": sum(1 for r in results if r["direction"] != "미확인"),
        "byOrigin": {o: {"total": sum(1 for r in results if r["origin"] == o), "usable": sum(1 for r in results if r["origin"] == o and r["status"] == "정상")}
                     for o in ("자동", "수동", "계산")},
        "missing": [{"id": r["id"], "label": r["label"], "status": r["status"], "reason": r["basis"]}
                    for r in results if r["status"] != "정상"],
        "note": "충족률은 지표 개수 비율 · 판정 가중치가 아님",
    }
    data_dates = [r["asOf"] for r in results if r["asOf"]]
    result = {
        "schemaVersion": 1,
        "ruleVersion": rules["ruleVersion"],
        "asOf": asof.isoformat(),
        "latestData": max(data_dates) if data_dates else None,
        "phase": {"state": state, "reasons": why, "rebound": rebound, "previous": previous, "momentum": mom,
                  "movingAverages": ma, "stressSources": sep["stressSources"]},
        "separation": sep,
        "causes": causes,
        "areas": {name: {**a, "groupStates": {g: groups[g]["state"] for g in a["groups"]}} for name, a in areas.items()},
        "groups": groups,
        "leading": {"indicators": [{"id": r["id"], "label": r["label"], "area": r["area"], "asOf": r["asOf"], "directionBasis": r.get("directionBasis")}
                                   for r in results if r["leading"]],
                    "areas": [a for a, v in areas.items() if v["leading"]]},
        "turns": find_turns(results, context.get("past")),
        "positives": positives,
        "negatives": negatives,
        "conflicts": conflicts,
        "conditions": {
            "rebound": evaluate_conditions(rules["phase"]["conditions"]["rebound"], flags),
            "trend": evaluate_conditions(rules["phase"]["conditions"]["trend"], flags),
            "invalidation": evaluate_conditions(rules["phase"]["invalidation"].get(state, []), flags),
        },
        "flags": flags,
        "crossChecks": checks,
        "coverage": coverage,
        "indicators": results,
        "notice": "자동 판정 · 가중치·점수·확률 없음 · 매수·매도 신호가 아님",
    }
    if rules.get("diagnostics"):
        # 별도 진단 · 위의 국면·영역·조건 계산이 끝난 뒤 덧붙이므로 판정에 되먹임되지 않는다
        result["inflationTurn"] = inflation_turn(inputs, rules, asof, I, areas)
        result["manufacturingCycle"] = manufacturing_cycle(inputs, rules, asof)
    result["comment"] = build_comment(result)
    return result


def compare(current, past, label):
    """전주·전월 대비 변화. past는 index.json의 기록(없으면 None)."""
    if not past:
        return {"window": label, "date": None, "text": "비교할 과거 판정 기록 없음"}
    changed = [f"{a} {past['areas'].get(a)} → {s}" for a, s in current["areas"].items() if past["areas"].get(a) != s]
    for key, name in (("environment", "매크로 환경"), ("direction", "매크로 방향"), ("trend", "주가 추세")):
        if past.get(key) and current.get(key) and past[key] != current[key]:
            changed.insert(0, f"{name} {past[key]} → {current[key]}")
    phase = current["phase"]
    return {"window": label, "date": past["date"], "phase": {"before": past["phase"], "after": phase},
            "areasChanged": changed,
            "text": (f"국면 {past['phase']} → {phase}" if past["phase"] != phase else f"국면 유지({phase})")
                    + (" · " + " · ".join(changed) if changed else " · 영역 판단 변화 없음")}


# ── 8. 백테스트용 시점 자르기 ──────────────────────────────────────────────

def as_of_view(inputs, day, rules):
    """day(date)에 공개돼 있었을 자료만 남긴 입력 사본. 공개 지연은 rules.availability의 근사값."""
    day = to_day(day)
    avail = rules["availability"]
    data = copy.deepcopy(inputs)
    credit, macro, equity = data.get("credit") or {}, data.get("macro") or {}, data.get("equity") or {}
    seen = lambda d, lag: to_day(d) + timedelta(days=lag) <= day
    seen_month = lambda d, lag: shift_month(to_day(d), 1) + timedelta(days=lag) <= day
    for key, row in (credit.get("series") or {}).items():
        points = row.get("points") or []
        if key in avail["monthly"]:
            row["points"] = [p for p in points if valid_day(p[0]) and seen_month(p[0], avail["monthly"][key])]
        else:
            row["points"] = [p for p in points if valid_day(p[0]) and seen(p[0], avail["daily"].get(key, 1))]
    cpi_seen = lambda m: month_day(m) and seen_month(month_day(m), avail["monthly"]["cpiDetail"])
    for row in ((credit.get("cpiDetail") or {}).get("series") or []):
        row["mom"] = [m for m in row.get("mom") or [] if cpi_seen(m[0])]
        for field in ("index", "indexNsa"):
            if isinstance(row.get(field), list):
                row[field] = [m for m in row[field] if cpi_seen(m[0])]
        if isinstance(row.get("firstIndex"), dict):
            row["firstIndex"] = {m: v for m, v in row["firstIndex"].items() if cpi_seen(m)}
    ip = (credit.get("industrialProduction") or {}).get("months")
    if isinstance(ip, dict):
        credit["industrialProduction"]["months"] = {m: v for m, v in ip.items()
                                                    if month_day(m) and seen_month(month_day(m), avail["monthly"]["industrialProduction"])}
    months = (credit.get("ismHistory") or {}).get("months")
    if isinstance(months, dict):
        credit["ismHistory"]["months"] = {m: v for m, v in months.items() if month_day(m) and seen_month(month_day(m), avail["monthly"]["ism"])}
    parts = credit.get("fsiParts")
    if isinstance(parts, dict) and not (valid_day(parts.get("date")) and seen(parts["date"], avail["daily"]["fsi"])):
        credit["fsiParts"] = None
    if macro:
        kept = [r for r in macro.get("releases") or [] if (r.get("releasedAt") or "")[:10] and to_day(r["releasedAt"][:10]) <= day]
        macro["releases"] = kept
        current = {}
        for r in sorted(kept, key=lambda r: r["releasedAt"]):
            current[r.get("kind")] = r.get("id")
        macro["current"] = current
        for row in (((macro.get("prices") or {}).get("series")) or {}).values():
            row["closes"] = [p for p in row.get("closes") or [] if valid_day(p[0]) and to_day(p[0]) <= day]
    if equity:
        market = equity.get("market") or {}
        for key, block in list(market.items()):
            if isinstance(block, dict) and (not valid_day(block.get("asOf")) or to_day(block["asOf"]) > day):
                market[key] = None
        history = [h for h in equity.get("history") or [] if isinstance(h, dict) and valid_day(h.get("day")) and to_day(h["day"]) <= day]
        equity["history"] = history
        if valid_day(equity.get("day")) and to_day(equity["day"]) > day:
            if history:
                last = history[-1]
                equity.update({"day": last["day"], "close": last.get("close"), "changePct": last.get("changePct"),
                               "maDay": last["day"], "below50": last.get("below50"), "below200": last.get("below200")})
            else:
                equity["close"] = None
    return data
