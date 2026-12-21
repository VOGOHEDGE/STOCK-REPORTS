"""미국 매크로 판단 엔진 실행기 — 파일 입출력과 날짜별 저장만 담당한다(판정은 engine.py).

저장
- us-engine/latest.json          최신 종합 판단(화면·외부에서 읽는 표시용 자료)
- us-engine/history/YYYY-MM-DD.json  그날(KST) 판단과 당시 사용한 관측치(지표별 현재값·비교 기준값·출처·시점)
- us-engine/index.json           날짜별 국면·영역 요약(전주·전월 비교와 백테스트 대조용)
- us-engine/timeline.json        S&P 500 차트 위 날짜별 국면 표시용(실제 저장 판단 + 현재 규칙 재판정 참고 계열, 가격 값은 담지 않음)
같은 날 여러 번 돌면 내용(판정 시각 제외)이 바뀐 때만 그날 파일을 덮어쓴다.

사용
  python us-engine/run.py                    # 오늘(KST) 판정 → 바뀌었으면 저장
  python us-engine/run.py --dry-run          # 판정 요약만 출력
  python us-engine/run.py --validate         # 저장 파일 형식 검사
  python us-engine/run.py --backtest 2026-11-01 2026-12-11   # 지금 가진 자료를 날짜별로 잘라 다시 판정(저장 안 함)
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import engine  # noqa: E402

ROOT = HERE.parent
KST = timezone(timedelta(hours=9))
INPUTS = {"credit": "us-credit/data.json", "macro": "us-macro/data.json", "equity": "us-equity/data.json"}


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def dump(path, data, compact=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(data, ensure_ascii=False, indent=1)
    path.write_text(text + "\n", encoding="utf-8")


def load_inputs(root):
    return {name: load(root / rel) for name, rel in INPUTS.items()}


def input_stamp(root, inputs):
    """당시 입력 파일의 수집 시각과 내용 해시(재현·감사용)."""
    out = {}
    for name, rel in INPUTS.items():
        raw = (root / rel).read_bytes() if (root / rel).exists() else b""
        data = inputs.get(name) or {}
        run = data.get("run") or {}
        out[name] = {"file": rel, "sha256": hashlib.sha256(raw).hexdigest()[:16],
                     "collectedAt": run.get("at") or data.get("updatedAt") or data.get("checkedAt")}
    return out


def summary_of(result):
    sep = result["separation"]
    return {"date": result["asOf"], "phase": result["phase"]["state"], "rebound": result["phase"].get("rebound"),
            "environment": sep["environment"], "direction": sep["direction"], "trend": sep["trend"],
            "momentum": result["phase"]["momentum"]["label"], "priceDate": result["phase"]["momentum"].get("asOf"),
            "areas": {a: v["environment"] for a, v in result["areas"].items()},
            "causes": {c["id"]: c["resolution"] for c in result["causes"] if c["status"] == "해당"},
            "coverage": result["coverage"]["ratio"], "ruleVersion": result["ruleVersion"],
            # 별도 진단(국면 미반영)의 날짜별 결과 · 진단 규칙 버전을 함께 남겨 조건 변경을 구분
            "inflationSignal": ((result.get("inflationTurn") or {}).get("candidate") or {}).get("state"),
            "manufacturingCycle": (((result.get("manufacturingCycle") or {}).get("latest")) or {}).get("cycle"),
            "diagnosticsVersion": (result.get("inflationTurn") or {}).get("version")}


def context_of(root, index, asof, rule_version):
    """저장 판단에서 최근 30일 원인과 1주 전 지표 방향(같은 규칙 버전만)."""
    entries = [e for e in (index or {}).get("entries") or [] if e["date"] < asof.isoformat() and e.get("ruleVersion") == rule_version]
    recent = [e for e in entries if date.fromisoformat(e["date"]) >= asof - timedelta(days=30)]
    prior = sorted({c for e in recent for c in (e.get("causes") or {})})
    week = past_entry({"entries": entries}, asof, 7, 7)
    past = None
    if week:
        data = load(root / "us-engine" / "history" / f"{week['date']}.json")
        if data:
            past = {"date": week["date"], "directions": {i["id"]: i.get("direction") for i in data.get("indicators") or []}}
    return {"priorCauses": prior, "past": past}


def past_entry(index, asof, days, slack):
    """asof보다 days일 이전(앞으로 slack일까지 허용)의 가장 늦은 기록."""
    target = asof - timedelta(days=days)
    best = None
    for entry in (index or {}).get("entries") or []:
        d = date.fromisoformat(entry["date"])
        if target - timedelta(days=slack) <= d <= target:
            best = entry
    return best


def previous_phase(index, asof):
    earlier = [e for e in (index or {}).get("entries") or [] if e["date"] < asof.isoformat()]
    return earlier[-1]["phase"] if earlier else None


def fingerprint(result):
    body = {k: v for k, v in result.items() if k not in ("judgedAt", "inputs")}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def judge_today(root, rules, now):
    asof = now.astimezone(KST).date()
    inputs = load_inputs(root)
    index = load(root / "us-engine" / "index.json") or {"schemaVersion": 1, "entries": []}
    result = engine.evaluate(inputs, rules, asof, previous_phase(index, asof),
                             context_of(root, index, asof, rules["ruleVersion"]))
    current = summary_of(result)
    same = {"entries": [e for e in index.get("entries") or [] if e.get("ruleVersion") == rules["ruleVersion"]]}
    result["changes"] = {
        "week": engine.compare(current, past_entry(same, asof, 7, 7), "전주"),
        "month": engine.compare(current, past_entry(same, asof, 30, 15), "전월"),
        "note": "같은 규칙 버전의 저장 판단끼리만 비교",
    }
    result["judgedAt"] = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    result["inputs"] = input_stamp(root, inputs)
    return result, index, current


def save(root, result, index, current, rules=None):
    folder = root / "us-engine"
    day_file = folder / "history" / f"{result['asOf']}.json"
    previous = load(day_file)
    changed = not (previous and fingerprint(previous) == fingerprint(result))
    if changed:
        dump(day_file, result, compact=True)
        dump(folder / "latest.json", result)
        entries = [e for e in index.get("entries") or [] if e["date"] != current["date"]] + [current]
        entries.sort(key=lambda e: e["date"])
        index = {"schemaVersion": 1, "notice": "날짜별 판단 요약 · 상세와 당시 관측치는 history/날짜.json", "entries": entries}
        dump(folder / "index.json", index)
    if rules is not None:
        timeline = build_timeline(root, rules, index, date.fromisoformat(result["asOf"]))
        if load(folder / "timeline.json") != timeline:
            dump(folder / "timeline.json", timeline, compact=True)
            changed = True
    return changed


def rejudge(inputs, rules, start, end):
    """보관 자료를 날짜별로 잘라 현재 규칙으로 다시 판정(평일만 · 직전 국면을 이어 받음)."""
    previous, out = None, []
    day = start
    while day <= end:
        if day.weekday() < 5:
            result = engine.evaluate(engine.as_of_view(inputs, day, rules), rules, day, previous)
            out.append(result)
            previous = result["phase"]["state"]
        day += timedelta(days=1)
    return out


def point_of(result):
    sep, phase = result["separation"], result["phase"]
    return {"date": result["asOf"], "phase": phase["state"], "rebound": phase.get("rebound"),
            "environment": sep["environment"], "direction": sep["direction"], "trend": sep["trend"],
            "momentum": phase["momentum"]["label"], "priceDate": phase["momentum"].get("asOf")}


def segments_of(points):
    out = []
    for p in points:
        if out and out[-1]["phase"] == p["phase"] and out[-1]["ruleVersion"] == p.get("ruleVersion"):
            out[-1]["end"] = p["date"]
        else:
            out.append({"start": p["date"], "end": p["date"], "phase": p["phase"], "ruleVersion": p.get("ruleVersion")})
    return out


def build_timeline(root, rules, index, asof):
    """S&P 500 차트 위에 날짜별 국면을 겹쳐 그리기 위한 자료.
    judged = 그날 실제로 저장한 판단(규칙 버전 포함) · rejudged = 보관 자료를 현재 규칙으로 다시 판정한 참고 계열(당시 판단 아님)."""
    judged = [{**{k: e.get(k) for k in ("date", "phase", "rebound", "environment", "direction", "trend", "momentum", "priceDate")},
               "ruleVersion": e.get("ruleVersion")} for e in (index or {}).get("entries") or []]
    inputs = load_inputs(root)
    credit = (inputs.get("credit") or {}).get("series") or {}
    # 일간 자료가 시작되기 전은 가격 모멘텀·금리 변화가 없어 모두 판단 유보이므로, 일간 자료 시작일부터 재판정한다.
    starts = [row["points"][0][0] for row in credit.values() if row.get("points") and row.get("frequency") == "일간"]
    rejudged = []
    if starts:
        start = date.fromisoformat(min(starts))
        rejudged = [{**point_of(r), "ruleVersion": rules["ruleVersion"]} for r in rejudge(inputs, rules, start, asof - timedelta(days=1))]
    return {
        "schemaVersion": 1,
        "purpose": "S&P 500 차트 위 날짜별 시장 국면 표시용 · 판정 가중치·점수·확률 없음",
        "states": rules["phase"]["states"],
        "dateBasis": "date = 판단 기준일(KST) · priceDate = 그 판단이 쓴 가격 모멘텀의 마지막 거래일(미국) · 차트는 priceDate로 맞춘다",
        "price": {"preferred": "S&P 500(us-equity/data.json history)",
                  "fallback": "나스닥 종합(us-macro/data.json prices · 이용 조건 확인 필요)",
                  "note": "가격 시계열은 이 파일에 담지 않는다(지수 자료 재배포 권한 미확인) · 화면에서 가격 자료와 날짜로 결합"},
        "judged": {"note": "그날 저장한 실제 판단 · 규칙 버전이 바뀌면 같은 국면이라도 구간을 나눈다",
                   "points": judged, "segments": segments_of(judged)},
        "rejudged": {"note": "보관 중인 관측치로 현재 규칙을 날짜별로 다시 적용한 참고 계열 · 당시 공개 시점·수정 전 값 미반영 · 실제 판단 이력 아님",
                     "ruleVersion": rules["ruleVersion"], "points": rejudged, "segments": segments_of(rejudged)},
    }


def validate(root, rules):
    errors = []
    states = set(rules["phase"]["states"])
    folder = root / "us-engine"
    index = load(folder / "index.json")
    if not index or index.get("schemaVersion") != 1 or not isinstance(index.get("entries"), list):
        return ["index.json 형식"]
    days = [e.get("date") for e in index["entries"]]
    if days != sorted(set(days)):
        errors.append("index 날짜 순서·중복")
    old_states = states | {"하락 둔화 및 바닥 탐색"}  # 규칙 2026-12-14.1 기록 허용
    old_areas = set(engine.AREA_STATES) | {"우호", "비우호", "판단 유보"}
    for e in index["entries"]:
        current = e.get("ruleVersion") == rules["ruleVersion"]
        if e.get("phase") not in (states if current else old_states):
            errors.append(f"{e.get('date')}: 국면 값")
        if set((e.get("areas") or {})) != set(rules["areas"]) or not set(e["areas"].values()) <= (set(engine.AREA_STATES) if current else old_areas):
            errors.append(f"{e.get('date')}: 영역")
        if not (folder / "history" / f"{e['date']}.json").exists():
            errors.append(f"{e['date']}: history 파일 없음")
    for path in sorted((folder / "history").glob("*.json")):
        data = load(path)
        if not data or not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.json", path.name) or data.get("asOf") != path.stem:
            errors.append(f"{path.name}: 파일명과 asOf 불일치")
            continue
        if data.get("phase", {}).get("state") not in (states if data.get("ruleVersion") == rules["ruleVersion"] else old_states):
            errors.append(f"{path.name}: 국면 값")
        if len(data.get("indicators") or []) != len(rules["indicators"]):
            errors.append(f"{path.name}: 지표 수")
        if path.stem > datetime.now(KST).date().isoformat():
            errors.append(f"{path.name}: 미래 날짜")
    latest = load(folder / "latest.json")
    if index["entries"] and (not latest or latest.get("asOf") != index["entries"][-1]["date"]):
        errors.append("latest.json이 index 마지막 날짜와 다름")
    timeline = load(folder / "timeline.json")
    if index["entries"]:
        if not timeline or timeline.get("schemaVersion") != 1:
            errors.append("timeline.json 없음 또는 형식")
        else:
            judged = [p["date"] for p in timeline["judged"]["points"]]
            if judged != [e["date"] for e in index["entries"]]:
                errors.append("timeline.json 판단 날짜가 index와 다름")
            rejudged = timeline["rejudged"]["points"]
            if [p["date"] for p in rejudged] != sorted({p["date"] for p in rejudged}) or any(p["phase"] not in states for p in rejudged):
                errors.append("timeline.json 재판정 계열 날짜·국면 값")
    return errors


def backtest(root, rules, start, end):
    rows = []
    for result in rejudge(load_inputs(root), rules, start, end):
        sep = result["separation"]
        rows.append((result["asOf"], result["phase"]["state"], f"A {sep['environment']}·B {sep['direction']}·C {sep['trend']}",
                     result["phase"]["momentum"]["label"], result["coverage"]["representativeRatio"],
                     "·".join(f"{a[:2]}{v['environment'][0]}{v['direction'][0]}" for a, v in result["areas"].items())))
    return rows


def describe(result):
    p, sep = result["phase"], result["separation"]
    lines = [f"판단 기준일 {result['asOf']} · 국면 {p['state']}" + (f" ({p['rebound']})" if p["rebound"] else ""),
             "  근거: " + " / ".join(p["reasons"]),
             f"  A 환경 {sep['environment']} ({sep['environmentReason']})",
             f"  B 방향 {sep['direction']} ({sep['directionReason']})",
             f"  C 주가 {sep['trend']} ({sep['trendReason']}) · 모멘텀 {p['momentum']['label']} · {p['momentum'].get('note', '')}",
             "  영역: " + " · ".join(f"{a} {v['environment']}/{v['direction']}/{v['speed']}" for a, v in result["areas"].items()),
             "  원인: " + " · ".join(f"{c['label']} {c['status']}" + (f"({c['resolution']})" if c["resolution"] else "") for c in result["causes"]),
             f"  괴리: {[d['label'] for d in sep['divergences']]} · 선행 후보: {[x['label'] for x in result['leading']['indicators']]}",
             f"  상충 {len(result['conflicts'])}건 · 충족률 {result['coverage']['ratio']}% (대표 {result['coverage']['representativeRatio']}%)"]
    lines += [f"  [{c['title']}] {c['text']}" for c in result["comment"]]
    if "changes" in result:
        lines.append(f"  전주: {result['changes']['week']['text']} / 전월: {result['changes']['month']['text']}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--validate", action="store_true")
    parser.add_argument("--backtest", nargs=2, metavar=("START", "END"))
    parser.add_argument("--json", action="store_true", help="--dry-run에서 전체 JSON 출력")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args(argv)
    root = Path(args.root)
    rules = load(HERE / "rules.json")
    if args.validate:
        errors = validate(root, rules)
        print("검증 통과" if not errors else "\n".join(errors))
        return 1 if errors else 0
    if args.backtest:
        for row in backtest(root, rules, date.fromisoformat(args.backtest[0]), date.fromisoformat(args.backtest[1])):
            print(" | ".join(str(x) for x in row))
        return 0
    result, index, current = judge_today(root, rules, datetime.now(timezone.utc))
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else describe(result))
        return 0
    changed = save(root, result, index, current, rules)
    print(("판단 저장 · " if changed else "판단 변화 없음 · ") + describe(result).splitlines()[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
