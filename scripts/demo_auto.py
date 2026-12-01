"""시연 자동 준비 스크립트 (docs/DEMO.md T-30 / T-10): 리허설 기록 초기화, 상태 점검, 카드 사전 생성 및 검사.

서버 컴퓨터에서 실행한다(시연 API는 로컬 요청만 허용):
    python -X utf8 scripts/demo_auto.py --at 18:00    # 대기 후 30분 전 초기화, 10분 전 점검 및 카드 생성
    python -X utf8 scripts/demo_auto.py --now         # 대기 없이 즉시 점검 및 카드 생성(초기화 생략)
로그: CORE_LOG_DIR(기본값 <저장소>/logs)/demo_auto_<date>.log. 종료 코드 0 = 준비 완료, 1 = 수정 필요.
"""
import argparse
import datetime as dt
import json
import os
import time
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_DIR = os.environ.get("CORE_LOG_DIR") or os.environ.get("DEMO_LOG_DIR") or os.path.join(REPO_ROOT, "logs")
LOG = os.path.join(LOG_DIR, f"demo_auto_{dt.date.today():%Y%m%d}.log")


def log(msg):
    line = f"{dt.datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def call(base, path, method="GET", timeout=30):
    req = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def status(base):
    try:
        return call(base, "/api/demo/status", timeout=15)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def wait_until(t, base, label):
    while dt.datetime.now() < t:
        s = status(base)
        log(f"[대기] {label} {t:%H:%M}까지 {int((t - dt.datetime.now()).total_seconds() // 60)}분 · 서버 {'켜짐' if s else '꺼짐 - 사용자가 켜야 함'}")
        time.sleep(min(300, max(1, (t - dt.datetime.now()).total_seconds())))


def check_status(s):
    """콘솔 상단 4칸과 같은 판단. 문제 목록을 돌려준다."""
    probs = []
    if not s:
        return ["서버가 꺼져 있음 (8000번)"]
    if not (s["ollama"].get("up") and s["ollama"].get("has_model")):
        probs.append(f"Ollama/모델 문제: {s['ollama']}")
    missing = [k for k, v in s["env"].items() if not v]
    if missing:
        probs.append(f"서버 창에 없는 값: {missing}")
    if not s.get("prefix_mode"):
        probs.append("LIVE_PREFIX_MODE=1 아님 - '이름: 내용' 대본이 한 사람 말로 잡힘")
    if not s.get("tunnel"):
        probs.append("터널 주소 없음 (logs/tunnel.log)")
    if not s["groups"]:
        probs.append("저장된 그룹 메시지 없음")
    return probs


def inspect(cards_resp):
    """미리 만든 카드에서 시연 전에 고칠 것: 실패한 카드, 중복 항목, 흐리는 말이 근거인데 '확정'인 항목."""
    probs, notes = [], []
    hedge_ids = {m["id"] for m in cards_resp["messages"] if m.get("hedges")}
    cards = cards_resp["cards"]
    if not cards:
        return ["카드가 하나도 없음"], notes
    for name, c in cards.items():
        if c.get("error"):
            probs.append(f"{name}: 카드 실패 {c['error'][:120]}")
            continue
        items = c.get("items_ko", [])
        seen = {}
        for it in items:
            key = tuple(sorted(it["evidence_ids"]))
            if key in seen:
                probs.append(f"{name}: 중복 항목 근거 {list(key)} ('{seen[key][:20]}' / '{it['summary'][:20]}')")
            seen[key] = it["summary"]
            if it["status"] == "확정" and hedge_ids & set(it["evidence_ids"]):
                probs.append(f"{name}: 흐리는 말이 근거인데 확정 - '{it['summary'][:40]}'")
        checked = [it for it in items if hedge_ids & set(it["evidence_ids"]) and it["status"] == "확인 필요"]
        notes.append(f"{name}({c.get('lang')}): 항목 {len(items)}개, 흐리는 말→확인 필요 {len(checked)}개")
    return probs, notes


def warm_and_inspect(base, tries=2):
    probs = []
    for n in range(1, tries + 1):
        log(f"[카드] 미리 만들기 {n}/{tries} 시작")
        call(base, "/api/demo/warm", "POST")
        t0 = time.time()
        while time.time() - t0 < 300:
            time.sleep(5)
            r = call(base, "/api/demo/cards")
            if r["status"] in ("done", "error"):
                break
        else:
            log("[카드] 5분 안에 끝나지 않음")
            continue
        log(f"[카드] {r['status']} · {r['progress']} · {int(time.time() - t0)}초")
        probs, notes = inspect(r)
        for x in notes:
            log("  " + x)
        if not probs:
            return []
        for x in probs:
            log("  [문제] " + x)
    return probs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--at", default="18:00", help="시연 시각 HH:MM (오늘)")
    ap.add_argument("--reset-before", type=int, default=30)
    ap.add_argument("--warm-before", type=int, default=10)
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--now", action="store_true", help="기다리지 않고 바로 확인·카드 만들기 (초기화 안 함)")
    a = ap.parse_args()
    demo = dt.datetime.combine(dt.date.today(), dt.time.fromisoformat(a.at))
    log(f"=== 시연 자동 준비 · 시연 {demo:%H:%M} · 로그 {LOG}")
    if not a.now:
        reset_at = demo - dt.timedelta(minutes=a.reset_before)
        wait_until(reset_at, a.base, "기록 초기화")
        warm_at = demo - dt.timedelta(minutes=a.warm_before)
        while dt.datetime.now() < warm_at and not status(a.base):
            log("[초기화] 서버 꺼짐 - 켜지면 초기화")
            time.sleep(60)
        if status(a.base):
            r = call(a.base, "/api/demo/reset", "POST")
            log(f"[초기화] 카드 연 기록 {r['card_opens_cleared']}개 지움 · 백업 {r['backup']}")
        else:
            log("[초기화] 건너뜀 - 서버가 꺼져 있음")
        wait_until(warm_at, a.base, "상태 확인·카드 만들기")
        while dt.datetime.now() < demo and not status(a.base):  # server started late: keep waiting until the demo
            log("[상태] 서버 꺼짐 - 켜지면 바로 카드를 만든다")
            time.sleep(30)
    probs = check_status(status(a.base))
    for x in probs:
        log("[상태] " + x)
    if probs and not status(a.base):
        log("=== 실패: 서버를 켠 뒤 `python -X utf8 scripts/demo_auto.py --now`")
        raise SystemExit(1)
    if not probs:
        log("[상태] 4칸 모두 정상")
    probs += warm_and_inspect(a.base)
    log("=== 준비 끝: 문제 없음" if not probs else f"=== 준비 끝: 확인할 것 {len(probs)}건 (위 [문제]·[상태] 줄)")
    raise SystemExit(1 if probs else 0)


if __name__ == "__main__":
    main()
