"""LIFF 쇼케이스·WebGPU 테스트·실제 대화 카드 페이지와 LINE 웹훅(poc1_webhook)을 한 서버에서 제공하는 PoC 서버.

실행 (F:\\DCU_Capstone_Env\\env.ps1 적용 후, 저장소 폴더에서):
  $env:LINE_CHANNEL_SECRET = "<Messaging API 채널 시크릿>"
  $env:LINE_LOGIN_CHANNEL_ID = "<LIFF가 속한 LINE Login 채널 ID>"
  $env:LIFF_ID_CARD / LIFF_ID_WEBGPU / LIFF_ID_LIVE = "<각 LIFF ID>"
  $env:LIVE_PREFIX_MODE = "1"   # 시험 모드: "이름: 내용" 메시지를 그 이름이 말한 것으로 본다
  python -m uvicorn liff_server:app --port 8000
경로:
  POST /callback, GET /stats      LINE 웹훅·수신 통계 (poc1_webhook 그대로)
  GET  /liff/*                    LIFF 페이지 (card.html, webgpu.html, live.html)
  GET  /api/config                페이지가 쓸 LIFF ID
  POST /api/webgpu-report         기기 테스트 결과 저장 (개인 정보 받지 않음)
  POST /api/live/me               LINE 액세스 토큰 검증 -> 내 그룹·시험 모드 참여자 목록
  POST /api/live/card             사람별 카드 생성(백그라운드) 상태 조회. 같은 요청을 다시 보내면 결과를 받는다
  POST /api/live/opened           카드를 본 시각 기록 (다음 '자리를 비운 사이'의 기준)
  GET  /demo/*, /api/demo/*       시연 화면(진행자 콘솔·카드 비교·흐리는 표현·평가 결과). 서버 컴퓨터에서만 열린다
"""
import glob
import json
import os
import queue
import re
import sqlite3
import threading
import time

import requests
from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import live_card
import poc1_webhook
from poc1_webhook import app  # /callback, /stats

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT_DB = os.environ.get("LIFF_REPORT_DB", os.path.join(HERE, "liff_reports.db"))
rcon = sqlite3.connect(REPORT_DB, check_same_thread=False)
rcon.execute("CREATE TABLE IF NOT EXISTS webgpu_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, received_at REAL, updated_at REAL, data TEXT)")
rcon.execute("CREATE TABLE IF NOT EXISTS liff_users(user_id TEXT PRIMARY KEY, display_name TEXT, updated_at REAL)")
rcon.execute("CREATE TABLE IF NOT EXISTS card_opens(user_id TEXT, group_id TEXT, persona TEXT, opened_at REAL, PRIMARY KEY(user_id, group_id, persona))")
rcon.commit()
DB_LOCK = threading.Lock()
MAX_BODY = 100_000


def prefix_mode():
    return os.environ.get("LIVE_PREFIX_MODE", "0") == "1"


@app.get("/api/config")
def config():
    return {"liff_id_card": os.environ.get("LIFF_ID_CARD", ""), "liff_id_webgpu": os.environ.get("LIFF_ID_WEBGPU", ""),
            "liff_id_live": os.environ.get("LIFF_ID_LIVE", "")}


@app.post("/api/webgpu-report")
async def webgpu_report(req: Request, update: int | None = None):
    body = await req.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "too large")
    try:
        data = json.loads(body)
    except ValueError:
        raise HTTPException(400, "bad json")
    if not isinstance(data, dict):
        raise HTTPException(400, "object expected")
    text, now = json.dumps(data, ensure_ascii=False), time.time()
    with DB_LOCK:
        if update is not None:
            cur = rcon.execute("UPDATE webgpu_reports SET data=?, updated_at=? WHERE id=? AND received_at > ?",
                               (text, now, update, now - 3600))  # 같은 기기의 1시간 이내 보고만 갱신
            if cur.rowcount:
                rcon.commit()
                return {"ok": True, "id": update}
        cur = rcon.execute("INSERT INTO webgpu_reports(received_at, updated_at, data) VALUES(?,?,?)", (now, now, text))
        rcon.commit()
    return {"ok": True, "id": cur.lastrowid}


# ---- 실제 대화 카드 ----
_token_cache = {}


def verify_token(token):
    """LIFF 액세스 토큰을 LINE에 확인해 사용자 ID·이름을 얻는다. 페이지가 보낸 이름은 믿지 않는다."""
    if not token:
        raise HTTPException(401, "access token required")
    hit = _token_cache.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    v = requests.get("https://api.line.me/oauth2/v2.1/verify", params={"access_token": token}, timeout=10)
    if v.status_code != 200:
        raise HTTPException(401, "invalid token")
    if str(v.json().get("client_id")) != os.environ.get("LINE_LOGIN_CHANNEL_ID", "") or v.json().get("expires_in", 0) <= 0:
        raise HTTPException(401, "token is not for this channel")
    p = requests.get("https://api.line.me/v2/profile", headers={"Authorization": f"Bearer {token}"}, timeout=10)
    if p.status_code != 200:
        raise HTTPException(401, "profile lookup failed")
    prof = p.json()
    me = {"user_id": prof["userId"], "display_name": prof.get("displayName", "")}
    _token_cache[token] = (time.time() + 300, me)
    return me


def remember_user(me):
    with DB_LOCK:
        rcon.execute("INSERT INTO liff_users VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name, updated_at=excluded.updated_at",
                     (me["user_id"], me["display_name"], time.time()))
        rcon.commit()


def known_names():
    with DB_LOCK:
        return dict(rcon.execute("SELECT user_id, display_name FROM liff_users").fetchall())


def last_opened(user_id, group_id, persona):
    with DB_LOCK:
        r = rcon.execute("SELECT opened_at FROM card_opens WHERE user_id=? AND group_id=? AND persona=?", (user_id, group_id, persona)).fetchone()
    return r[0] * 1000 if r else None  # 메시지 ts와 같은 밀리초


def resolve(me, group_id, persona):
    groups = live_card.groups_for_user(poc1_webhook.DB, me["user_id"])
    if not groups:
        raise HTTPException(404, "이 계정이 메시지를 보낸 그룹 대화를 찾지 못했습니다")
    g = group_id if group_id in groups else groups[0]
    msgs = live_card.build_messages(live_card.load_rows(poc1_webhook.DB, g), known_names(), prefix_mode())
    people = live_card.participants(msgs)
    viewer = me["display_name"]
    if prefix_mode() and persona:
        if persona not in people:
            raise HTTPException(400, "이 대화에 없는 참여자")
        viewer = persona
    return g, viewer, people, len(msgs)


class LiveReq(BaseModel):
    access_token: str
    group_id: str | None = None
    persona: str | None = None
    mode: str = "away"
    lang: str | None = None


JOBS = {}
LAST_GOOD = {}  # (그룹, 보는 사람, 언어, 범위) -> 마지막으로 성공한 카드. 모델이 실패해도 시연이 멈추지 않게
LLM_LOCK = threading.Lock()
RETRY_AFTER = 10  # 실패한 작업은 이 초가 지나면 다시 시도


def _run(key, kw):
    try:
        with LLM_LOCK:  # GPU 하나라 한 번에 한 카드씩
            card = live_card.make_card(**kw)
        JOBS[key] = {"status": "done", "card": card, "at": time.time()}
        LAST_GOOD[key[:4]] = card
    except Exception as e:  # noqa: BLE001
        prev = LAST_GOOD.get(key[:4])
        if prev is not None:  # 이전 결과를 '이전 결과' 표시와 함께 보여 준다
            JOBS[key] = {"status": "done", "card": prev, "stale": True, "error": str(e)[:300], "at": time.time()}
        else:
            JOBS[key] = {"status": "error", "error": str(e)[:300], "at": time.time()}


@app.post("/api/live/me")
def live_me(req: LiveReq):
    me = verify_token(req.access_token)
    remember_user(me)
    g, viewer, people, n = resolve(me, req.group_id, None)
    return {"display_name": me["display_name"], "group_id": g, "prefix_mode": prefix_mode(),
            "participants": people, "message_count": n}


@app.post("/api/live/card")
def live_card_ep(req: LiveReq):
    me = verify_token(req.access_token)
    g, viewer, people, n = resolve(me, req.group_id, req.persona)
    mode = req.mode if req.mode in ("away", "recent") else "away"
    since = last_opened(me["user_id"], g, viewer) if mode == "away" else None
    lang = (people.get(viewer) if prefix_mode() and req.persona else req.lang) or "ko"
    lang = lang if lang in ("ko", "ja", "en", "zh") else "en"
    key = (g, viewer, lang, mode, n, since)
    job = JOBS.get(key)
    if job is not None and (job["status"] == "error" or job.get("stale")) and time.time() - job["at"] > RETRY_AFTER:
        job = None
    if job is None:
        JOBS[key] = {"status": "running", "at": time.time()}
        kw = dict(db=poc1_webhook.DB, group_id=g, viewer=viewer, names=known_names(), lang=lang,
                  last_opened_ts=since, mode=mode, prefix_mode=prefix_mode())
        threading.Thread(target=_run, args=(key, kw), daemon=True).start()
        job = JOBS[key]
    return {**{k: v for k, v in job.items() if k != "at"}, "group_id": g, "viewer": viewer}


@app.post("/api/live/opened")
def live_opened(req: LiveReq):
    me = verify_token(req.access_token)
    g, viewer, _, _ = resolve(me, req.group_id, req.persona)
    with DB_LOCK:
        rcon.execute("INSERT INTO card_opens VALUES(?,?,?,?) ON CONFLICT(user_id, group_id, persona) DO UPDATE SET opened_at=excluded.opened_at",
                     (me["user_id"], g, viewer, time.time()))
        rcon.commit()
    return {"ok": True}


# ---- 시연용 화면·API (이 컴퓨터에서만. 터널로 들어온 요청은 막는다: 그룹 메시지를 보여 주고 LLM을 돌리기 때문) ----
LOG_DIR = os.environ.get("DEMO_LOG_DIR", os.path.normpath(os.path.join(HERE, "..", "logs")))
LOCAL_HOSTS = {"127.0.0.1", "::1", "localhost", "testclient"}
DEMO = {"status": "idle", "group_id": None, "cards": {}, "progress": "", "at": None}


@app.middleware("http")
async def demo_local_only(request: Request, call_next):
    p = request.url.path
    if p.startswith("/demo") or p.startswith("/api/demo"):
        host = request.client.host if request.client else ""
        if host not in LOCAL_HOSTS or "cf-connecting-ip" in request.headers or "x-forwarded-for" in request.headers:
            return JSONResponse({"detail": "시연 화면은 서버 컴퓨터에서만 열 수 있습니다"}, status_code=403)
    resp = await call_next(request)
    if p.startswith(("/demo", "/liff")):
        resp.headers["Cache-Control"] = "no-cache"  # 서버를 다시 켠 뒤 옛 화면이 (LINE 앱 브라우저) 캐시에서 나오지 않게
    return resp


def latest_group():
    con = sqlite3.connect(poc1_webhook.DB)
    try:
        r = con.execute("SELECT group_id FROM messages WHERE group_id IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
    finally:
        con.close()
    return r[0] if r else None


def group_messages(g):
    msgs = live_card.build_messages(live_card.load_rows(poc1_webhook.DB, g), known_names(), prefix_mode())
    for m in msgs:
        m["hedges"] = live_card.hedge_phrases(m["text"])
    return msgs


def tunnel_info():
    path = os.path.join(LOG_DIR, "tunnel.log")
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    urls = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
    return {"url": urls[-1], "log_modified": os.path.getmtime(path)} if urls else None


@app.get("/api/demo/status")
def demo_status():
    ollama = {"up": False, "loaded": []}
    try:
        tags = requests.get(f"{live_card.HOST}/api/tags", timeout=2).json()
        ps = requests.get(f"{live_card.HOST}/api/ps", timeout=2).json()
        ollama = {"up": True, "has_model": any(m["name"] == live_card.MODEL for m in tags.get("models", [])),
                  "loaded": [{"name": m["name"], "vram_mb": round(m.get("size_vram", 0) / 2**20), "expires_at": m.get("expires_at")}
                             for m in ps.get("models", [])]}
    except (requests.RequestException, ValueError):
        pass
    con = sqlite3.connect(poc1_webhook.DB)
    try:
        groups = [{"group_id": g, "count": n, "last_ts": t} for g, n, t in con.execute(
            "SELECT group_id, COUNT(*), MAX(ts) FROM messages GROUP BY group_id ORDER BY 3 DESC")]
    finally:
        con.close()
    with DB_LOCK:
        opens = rcon.execute("SELECT COUNT(*) FROM card_opens").fetchone()[0]
    g = latest_group()
    recent = group_messages(g)[-6:] if g else []
    env = {k: bool(os.environ.get(k)) for k in ("LINE_CHANNEL_SECRET", "LINE_LOGIN_CHANNEL_ID", "LIFF_ID_LIVE", "LIFF_ID_CARD")}
    return {"model": live_card.MODEL, "ollama": ollama, "groups": groups, "recent": recent, "card_opens": opens,
            "prefix_mode": prefix_mode(), "env": env, "tunnel": tunnel_info(), "now": time.time(),
            "demo": {k: v for k, v in DEMO.items() if k != "cards"}, "jobs": len(JOBS)}


def _warm(g):
    live_card._EXTRACT_CACHE.clear()  # '다시 만들기'는 추출부터 새로 (결과가 이상할 때 다시 뽑기)
    live_card._TRANSLATE_CACHE.clear()
    try:
        people = live_card.participants(group_messages(g))
        cards = {}
        for name, lang in people.items():
            DEMO["progress"] = f"{name} 카드 만드는 중 ({len(cards) + 1}/{len(people)})"
            try:
                with LLM_LOCK:
                    cards[name] = live_card.make_card(db=poc1_webhook.DB, group_id=g, viewer=name, names=known_names(),
                                                      lang=lang, mode="recent", prefix_mode=prefix_mode())
                LAST_GOOD[(g, name, lang, "recent")] = cards[name]
            except Exception as e:  # noqa: BLE001
                cards[name] = {"viewer": name, "lang": lang, "error": str(e)[:300]}
            DEMO["cards"] = dict(cards)
        DEMO.update(status="done", progress=f"{len(cards)}명 완료", at=time.time())
    except Exception as e:  # noqa: BLE001
        DEMO.update(status="error", progress=str(e)[:300], at=time.time())


@app.post("/api/demo/warm")
def demo_warm():
    """최신 그룹의 참여자 전원 카드를 미리 만든다 (최근 대화 범위라 추출은 한 번, 번역만 사람별)."""
    if DEMO["status"] == "running":
        return {k: v for k, v in DEMO.items() if k != "cards"}
    g = latest_group()
    if not g:
        raise HTTPException(404, "저장된 그룹 메시지가 없습니다")
    DEMO.update(status="running", group_id=g, cards={}, progress="시작", at=time.time())
    threading.Thread(target=_warm, args=(g,), daemon=True).start()
    return {k: v for k, v in DEMO.items() if k != "cards"}


@app.get("/api/demo/cards")
def demo_cards():
    g = DEMO["group_id"] or latest_group()
    msgs = group_messages(g)[-live_card.RECENT:] if g else []
    return {"group_id": g, "status": DEMO["status"], "progress": DEMO["progress"], "at": DEMO["at"],
            "participants": live_card.participants(msgs) if msgs else {}, "messages": msgs, "cards": DEMO["cards"]}


@app.post("/api/demo/reset")
def demo_reset():
    """리허설 기록 정리: 두 DB를 백업한 뒤 '카드를 연 시각'과 작업 결과만 지운다. 메시지는 지우지 않는다."""
    d = os.path.join(LOG_DIR, "backup_" + time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(d, exist_ok=True)
    for src in (poc1_webhook.DB, REPORT_DB):
        s, t = sqlite3.connect(src), sqlite3.connect(os.path.join(d, os.path.basename(src)))
        try:
            s.backup(t)
        finally:
            s.close()
            t.close()
    with DB_LOCK:
        n = rcon.execute("DELETE FROM card_opens").rowcount
        rcon.commit()
    JOBS.clear()
    LAST_GOOD.clear()
    DEMO.update(status="idle", group_id=None, cards={}, progress="", at=None)
    return {"ok": True, "backup": d, "card_opens_cleared": n}


@app.get("/api/demo/eval")
def demo_eval(run: str | None = None):
    """run 을 안 주면 조건이 가장 많은 실행(같으면 최신)을 보여 준다."""
    runs = {}
    for p in glob.glob(os.path.join(HERE, "eval_runs", "*", "compare.json")):
        with open(p, encoding="utf-8") as f:
            runs[os.path.basename(os.path.dirname(p))] = (json.load(f), os.path.getmtime(p))
    if not runs:
        raise HTTPException(404, "eval_runs 에 compare.json 이 없습니다 (run_eval.py --compare 먼저)")
    name = run if run in runs else max(runs, key=lambda k: (len(runs[k][0]["rows"]), runs[k][1]))
    listing = [{"name": k, "rows": len(v[0]["rows"]), "modified": v[1]} for k, v in sorted(runs.items(), key=lambda kv: -kv[1][1])]
    return {"run": name, "runs": listing, "path": f"eval_runs/{name}/compare.json", **runs[name][0]}


def _latest_summary(prefix):
    found = []
    for p in glob.glob(os.path.join(HERE, "eval_runs", f"{prefix}*", "summary.json")):
        try:
            with open(p, encoding="utf-8") as fh:
                data = json.load(fh)
            found.append((os.path.getmtime(p), os.path.basename(os.path.dirname(p)), data))
        except (OSError, ValueError):
            pass
    if not found:
        return None
    _, name, data = max(found, key=lambda x: x[0])
    return {"run": name, "path": f"eval_runs/{name}/summary.json", **data}


@app.get("/api/demo/experiments")
def demo_experiments():
    """흐리는 표현(hedge_*)·번역 방식 비교(translate_*)·주제 분할(topic_*) 최신 실험 요약을 돌려준다."""
    return {"hedge": _latest_summary("hedge_builtin_") or _latest_summary("hedge_"),
            "translate": _latest_summary("translate_"),
            "topic": _latest_summary("topic_")}


# ---- 듀얼 모니터 쇼케이스 동기화 & 실시간 Ollama 스트림 API ----
SHOWCASE_LOCK = threading.Lock()
SHOWCASE_SUBS = set()
SHOWCASE_STATE = {"type": "STATE", "mode": "screensaver", "act": 0, "actTitle": "Screensaver", "elapsedMs": 0, "durationMs": 90000, "ts": 0}


def _showcase_broadcast(evt):
    data = json.dumps(evt, ensure_ascii=False)
    with SHOWCASE_LOCK:
        if evt.get("type") != "CONTROL":
            SHOWCASE_STATE.update(evt)
        dead = []
        for q in list(SHOWCASE_SUBS):
            try:
                q.put_nowait(data)
            except queue.Full:
                dead.append(q)
        for q in dead:
            SHOWCASE_SUBS.discard(q)


@app.post("/api/demo/showcase/sync")
async def demo_showcase_sync(req: Request):
    body = await req.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "too large")
    try:
        evt = json.loads(body)
    except ValueError:
        raise HTTPException(400, "bad json")
    if not isinstance(evt, dict):
        raise HTTPException(400, "object expected")
    _showcase_broadcast(evt)
    return {"ok": True, "subscribers": len(SHOWCASE_SUBS)}


@app.get("/api/demo/showcase/state")
def demo_showcase_state():
    with SHOWCASE_LOCK:
        return dict(SHOWCASE_STATE)


@app.get("/api/demo/showcase/events")
def demo_showcase_events():
    q = queue.Queue(maxsize=128)
    with SHOWCASE_LOCK:
        SHOWCASE_SUBS.add(q)
        snap = json.dumps(SHOWCASE_STATE, ensure_ascii=False)

    def stream():
        try:
            yield f"data: {snap}\n\n"
            while True:
                try:
                    msg = q.get(timeout=15)
                    yield f"data: {msg}\n\n"
                except queue.Empty:
                    yield ": ping\n\n"
        finally:
            with SHOWCASE_LOCK:
                SHOWCASE_SUBS.discard(q)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _load_json_safe(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


@app.get("/api/demo/showcase/bundle")
def demo_showcase_bundle():
    """듀얼 모니터 쇼케이스용 통합 번들: 4언어 시나리오 + 실제 규칙 트레이스 + 최신 실측 벤치마크."""
    bundle = _load_json_safe(os.path.join(HERE, "demo", "showcase_bundle.json")) or {"meta": {}, "benchmarks": {}}
    bundle.setdefault("meta", {})["model"] = live_card.MODEL
    bm = bundle.setdefault("benchmarks", {})

    # 최신 다중 모델 비교(models_dev* 우선, 없으면 models_poc*) 자동 주입
    for pat in ("models_dev*", "models_poc*"):
        files = sorted(glob.glob(os.path.join(HERE, "eval_runs", pat, "models.json")), key=os.path.getmtime, reverse=True)
        if files:
            mj = _load_json_safe(files[0])
            if mj and mj.get("rows"):
                bm["models_source"] = mj.get("meta", {}).get("source", pat)
                bm["models"] = [
                    {
                        "model": r["model"],
                        "vram_gb": (r.get("ps") or {}).get("vram_gb"),
                        "gpu_pct": (r.get("ps") or {}).get("gpu_pct"),
                        "succeeded": r.get("succeeded"),
                        "attempted": r.get("attempted"),
                        **{k: (r.get("overall") or {}).get(k, {}).get("mean")
                           for k in ("status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "seconds")},
                    }
                    for r in mj["rows"] if r.get("overall")
                ]
                break

    # 최신 규칙 절제 결과 자동 주입
    ab_files = sorted(glob.glob(os.path.join(HERE, "eval_runs", "ablation_*", "ablation_rules.json")), key=os.path.getmtime, reverse=True)
    if ab_files:
        aj = _load_json_safe(ab_files[0])
        if aj and aj.get("rows"):
            bm["rule_ablation_model"] = aj.get("meta", {}).get("model")
            bm["rule_ablation"] = [
                {"condition": r["condition"],
                 **{k: (r.get("overall") or {}).get(k, {}).get("mean")
                    for k in ("status_acc", "critical_mislabel", "hedge_confirmed", "recall")}}
                for r in aj["rows"] if r.get("overall")
            ]

    tr = _latest_summary("translate_")
    if tr and tr.get("summary"):
        bm["translate"] = tr["summary"].get("overall")
    hg = _latest_summary("hedge_builtin_")
    if hg and hg.get("summary"):
        bm["hedge_summary"] = hg["summary"]
    pt = _latest_summary("poc_think_")
    if pt and pt.get("summary"):
        ov = pt["summary"].get("overall") or {}
        bm["poc_think"] = {
            "model": (pt.get("meta") or {}).get("model"),
            "think": True,
            "status_acc": (ov.get("status_acc") or {}).get("mean"),
            "critical": (ov.get("critical_mislabel") or {}).get("mean"),
            "hedge_confirmed": (ov.get("hedge_confirmed") or {}).get("mean"),
            "recall": (ov.get("recall") or {}).get("mean"),
            "person_acc": (ov.get("person_acc") or {}).get("mean"),
            "seconds": (ov.get("seconds") or {}).get("mean"),
            "seeds": (pt.get("meta") or {}).get("seeds"),
            "n_items": pt["summary"].get("gold_items"),
            "n_scenarios": pt["summary"].get("n_scenarios"),
        }
    return bundle


LIVE_STREAM_LOCK = threading.Lock()


@app.post("/api/demo/showcase/live-stream")
def demo_showcase_live_stream():
    """실제 로컬 Ollama로 쇼케이스 대화를 실시간 스트리밍(thinking + JSON 토큰 + 규칙 엔진 로그)한다.
    이미 실행 중이면 409 Conflict로 거절하고, 락 획득·해제는 제너레이터 내부 try/finally로 묶어 누수를 막는다."""
    if LIVE_STREAM_LOCK.locked():
        return JSONResponse({"detail": "live-stream already running"}, status_code=409)
    bundle = _load_json_safe(os.path.join(HERE, "demo", "showcase_bundle.json")) or {}
    scen = bundle.get("scenario") or {}
    parts = scen.get("participants", {})
    win = scen.get("messages", [])
    conv = {"participants": parts,
            "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}

    def gen():
        def send(obj):
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        if not LIVE_STREAM_LOCK.acquire(blocking=False):
            yield send({"type": "error", "message": "live-stream already running"})
            return
        t0 = time.time()
        resp = None
        try:
            yield send({"type": "start", "model": live_card.MODEL, "think": True, "messages": len(win), "ts": t0})
            prompt = live_card.build_prompt(conv)
            sys_msg = live_card.SYSTEM_V3 + live_card.poc2_v2.THINK_BRIEF
            body = {
                "model": live_card.MODEL,
                "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
                "format": live_card.Result3.model_json_schema(),
                "stream": True,
                "keep_alive": live_card.poc2_v2.KEEP_ALIVE,
                "options": {"temperature": 0, "seed": 1, "num_ctx": 8192, "num_predict": 4096},
            }
            if live_card.MODEL not in live_card.poc2_v2._NO_THINK_MODELS:
                body["think"] = True
            raw_parts = []
            with LLM_LOCK:
                resp = requests.post(f"{live_card.HOST}/api/chat", json=body, stream=True, timeout=180)
                if resp.status_code == 400 and "think" in body:
                    resp.close()
                    live_card.poc2_v2._NO_THINK_MODELS.add(live_card.MODEL)
                    body.pop("think", None)
                    resp = requests.post(f"{live_card.HOST}/api/chat", json=body, stream=True, timeout=180)
                resp.raise_for_status()
                for line in resp.iter_lines(decode_unicode=True):
                    if not line:
                        continue
                    chunk = json.loads(line)
                    msg = chunk.get("message") or {}
                    if msg.get("thinking"):
                        yield send({"type": "think", "text": msg["thinking"]})
                    if msg.get("content"):
                        raw_parts.append(msg["content"])
                        yield send({"type": "token", "text": msg["content"]})
                    if chunk.get("done"):
                        yield send({"type": "llm_done", "seconds": round(time.time() - t0, 2),
                                    "eval_count": chunk.get("eval_count"), "prompt_eval_count": chunk.get("prompt_eval_count")})
            raw = "".join(raw_parts)
            items = [live_card.Item(**it.model_dump()) for it in live_card.Result3.model_validate_json(raw).items]
            ids = {m["id"] for m in win}
            for it in items:
                it.evidence_ids = [e for e in it.evidence_ids if e in ids]
            rules_log = live_card.apply_rules(items, conv)
            rules_log += live_card.card_rules(items, win)
            items = live_card.dedup_and_align(items, win)
            for name, lang in parts.items():
                for uq in live_card.unanswered_to(win, name, lang if lang in live_card.UNANSWERED else "en"):
                    rules_log.append(f"UNANSWERED #{uq['evidence'][0]}: {name} 미답 질문 복구")
            for rl in rules_log:
                yield send({"type": "rule", "line": rl})
            yield send({"type": "done", "items": [it.model_dump() for it in items], "rules_log": rules_log,
                        "seconds": round(time.time() - t0, 2)})
        except Exception as e:  # noqa: BLE001
            yield send({"type": "error", "message": str(e)[:300]})
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
            LIVE_STREAM_LOCK.release()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


app.mount("/demo", StaticFiles(directory=os.path.join(HERE, "demo"), html=True), name="demo")
app.mount("/liff", StaticFiles(directory=os.path.join(HERE, "liff"), html=True), name="liff")