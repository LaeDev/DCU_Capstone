"""CORE 통합 서버: LINE 웹훅, LIFF 라이브 카드, 시연 콘솔, 듀얼 모니터 쇼케이스 백엔드.

실행 예 (저장소 루트에서):
    uvicorn core.server:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import glob
import json
import os
import queue
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import extractor, live_card, webhook

REPO_ROOT: Path = Path(__file__).resolve().parent.parent
MAX_BODY: int = 100_000
LOCAL_HOSTS: set[str] = {"127.0.0.1", "::1", "localhost", "testclient"}
RETRY_AFTER: int = 10


def get_log_dir() -> str:
    """로그 디렉터리 경로를 환경변수 또는 저장소 기준 상대경로로 반환한다."""
    return os.environ.get("CORE_LOG_DIR") or os.environ.get("DEMO_LOG_DIR") or str(REPO_ROOT / "logs")


def prefix_mode() -> bool:
    return os.environ.get("LIVE_PREFIX_MODE", "0") == "1"


class ReportStore:
    """LIFF 사용자 캐시, 카드 열람 시각, WebGPU 기기 보고를 관리하는 SQLite 저장소."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = os.path.abspath(os.fspath(path))
        parent = os.path.dirname(self.path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.lock = threading.Lock()
        self.con = sqlite3.connect(self.path, check_same_thread=False)
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS webgpu_reports("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, received_at REAL, updated_at REAL, data TEXT)"
        )
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS liff_users(user_id TEXT PRIMARY KEY, display_name TEXT, updated_at REAL)"
        )
        self.con.execute(
            "CREATE TABLE IF NOT EXISTS card_opens("
            "user_id TEXT, group_id TEXT, persona TEXT, opened_at REAL, PRIMARY KEY(user_id, group_id, persona))"
        )
        self.con.commit()

    def upsert_webgpu_report(self, data: dict[str, Any], update_id: int | None = None) -> int:
        text = json.dumps(data, ensure_ascii=False)
        now = time.time()
        with self.lock:
            if update_id is not None:
                cur = self.con.execute(
                    "UPDATE webgpu_reports SET data=?, updated_at=? WHERE id=? AND received_at > ?",
                    (text, now, update_id, now - 3600),
                )
                if cur.rowcount:
                    self.con.commit()
                    return update_id
            cur = self.con.execute(
                "INSERT INTO webgpu_reports(received_at, updated_at, data) VALUES(?,?,?)",
                (now, now, text),
            )
            self.con.commit()
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def remember_user(self, user_id: str, display_name: str) -> None:
        with self.lock:
            self.con.execute(
                "INSERT INTO liff_users VALUES(?,?,?) "
                "ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name, updated_at=excluded.updated_at",
                (user_id, display_name, time.time()),
            )
            self.con.commit()

    def known_names(self) -> dict[str, str]:
        with self.lock:
            return dict(self.con.execute("SELECT user_id, display_name FROM liff_users").fetchall())

    def last_opened_ms(self, user_id: str, group_id: str, persona: str) -> float | None:
        with self.lock:
            row = self.con.execute(
                "SELECT opened_at FROM card_opens WHERE user_id=? AND group_id=? AND persona=?",
                (user_id, group_id, persona),
            ).fetchone()
        return row[0] * 1000 if row else None

    def record_open(self, user_id: str, group_id: str, persona: str) -> None:
        with self.lock:
            self.con.execute(
                "INSERT INTO card_opens VALUES(?,?,?,?) "
                "ON CONFLICT(user_id, group_id, persona) DO UPDATE SET opened_at=excluded.opened_at",
                (user_id, group_id, persona, time.time()),
            )
            self.con.commit()

    def count_card_opens(self) -> int:
        with self.lock:
            return int(self.con.execute("SELECT COUNT(*) FROM card_opens").fetchone()[0])

    def clear_card_opens(self) -> int:
        with self.lock:
            count = self.con.execute("DELETE FROM card_opens").rowcount
            self.con.commit()
        return int(count)

    def backup_to(self, dest_path: str | os.PathLike[str]) -> None:
        target = Path(dest_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            dst = sqlite3.connect(str(target))
            try:
                self.con.backup(dst)
            finally:
                dst.close()

    def close(self) -> None:
        with self.lock:
            self.con.close()


_REPORT_LOCK = threading.Lock()
_report_store: ReportStore | None = None


def get_report_store() -> ReportStore:
    """LIFF 보조 SQLite 저장소를 지연 초기화해 반환한다."""
    global _report_store
    with _REPORT_LOCK:
        if _report_store is None:
            default_path = os.environ.get("LIFF_REPORT_DB", str(REPO_ROOT / "liff_reports.db"))
            _report_store = ReportStore(default_path)
        return _report_store


def configure_report_store(path: str | os.PathLike[str] | None = None) -> ReportStore | None:
    """LIFF 보조 저장소 경로를 재설정한다(테스트 격리용)."""
    global _report_store
    with _REPORT_LOCK:
        if _report_store is not None:
            try:
                _report_store.close()
            except Exception:  # noqa: BLE001
                pass
            _report_store = None
        if path is None:
            return None
        _report_store = ReportStore(path)
        return _report_store


# ---- FastAPI 앱 및 미들웨어 ----
app = FastAPI(title="CORE Live Card & Showcase Server")
app.include_router(webhook.router)


@app.middleware("http")
async def demo_local_only(request: Request, call_next: Any) -> Any:
    path = request.url.path
    if path.startswith("/demo") or path.startswith("/api/demo"):
        host = request.client.host if request.client else ""
        if host not in LOCAL_HOSTS or "cf-connecting-ip" in request.headers or "x-forwarded-for" in request.headers:
            return JSONResponse({"detail": "시연 화면은 서버 컴퓨터에서만 열 수 있습니다"}, status_code=403)
    resp = await call_next(request)
    if path.startswith(("/demo", "/liff")):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


# ---- LIFF 설정 및 WebGPU 기기 보고 ----
@app.get("/api/config")
def config() -> dict[str, str]:
    return {
        "liff_id_card": os.environ.get("LIFF_ID_CARD", ""),
        "liff_id_webgpu": os.environ.get("LIFF_ID_WEBGPU", ""),
        "liff_id_live": os.environ.get("LIFF_ID_LIVE", ""),
    }


@app.post("/api/webgpu-report")
async def webgpu_report(req: Request, update: int | None = None) -> dict[str, Any]:
    body = await req.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "too large")
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "bad json") from exc
    if not isinstance(data, dict):
        raise HTTPException(400, "object expected")
    row_id = get_report_store().upsert_webgpu_report(data, update_id=update)
    return {"ok": True, "id": row_id}


# ---- 실제 대화 카드 API ----
_token_cache: dict[str, tuple[float, dict[str, str]]] = {}


def verify_token(token: str) -> dict[str, str]:
    """LIFF 액세스 토큰을 LINE에 검증해 사용자 ID와 표시 이름을 얻는다."""
    if not token:
        raise HTTPException(401, "access token required")
    hit = _token_cache.get(token)
    if hit and hit[0] > time.time():
        return hit[1]
    verify_resp = requests.get("https://api.line.me/oauth2/v2.1/verify", params={"access_token": token}, timeout=10)
    if verify_resp.status_code != 200:
        raise HTTPException(401, "invalid token")
    vdata = verify_resp.json()
    if str(vdata.get("client_id")) != os.environ.get("LINE_LOGIN_CHANNEL_ID", "") or vdata.get("expires_in", 0) <= 0:
        raise HTTPException(401, "token is not for this channel")
    profile_resp = requests.get(
        "https://api.line.me/v2/profile",
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
    )
    if profile_resp.status_code != 200:
        raise HTTPException(401, "profile lookup failed")
    prof = profile_resp.json()
    me = {"user_id": prof["userId"], "display_name": prof.get("displayName", "")}
    _token_cache[token] = (time.time() + 300, me)
    return me


def resolve(
    me: dict[str, str],
    group_id: str | None,
    persona: str | None,
) -> tuple[str, str, dict[str, str], int]:
    msg_store = webhook.get_store()
    groups = msg_store.groups_for_user(me["user_id"])
    if not groups:
        raise HTTPException(404, "이 계정이 메시지를 보낸 그룹 대화를 찾지 못했습니다")
    group = group_id if group_id in groups else groups[0]
    msgs = live_card.build_messages(msg_store.load_rows(group), get_report_store().known_names(), prefix_mode())
    people = live_card.participants(msgs)
    viewer = me["display_name"]
    if prefix_mode() and persona:
        if persona not in people:
            raise HTTPException(400, "이 대화에 없는 참여자")
        viewer = persona
    return group, viewer, people, len(msgs)


class LiveReq(BaseModel):
    access_token: str
    group_id: str | None = None
    persona: str | None = None
    mode: str = "away"
    lang: str | None = None


JOBS: dict[tuple[Any, ...], dict[str, Any]] = {}
LAST_GOOD: dict[tuple[Any, ...], dict[str, Any]] = {}
LLM_LOCK = threading.Lock()


def _run_card_job(key: tuple[Any, ...], kw: dict[str, Any]) -> None:
    try:
        with LLM_LOCK:
            card = live_card.make_card(**kw)
        JOBS[key] = {"status": "done", "card": card, "at": time.time()}
        LAST_GOOD[key[:4]] = card
    except Exception as exc:  # noqa: BLE001
        prev = LAST_GOOD.get(key[:4])
        if prev is not None:
            JOBS[key] = {"status": "done", "card": prev, "stale": True, "error": str(exc)[:300], "at": time.time()}
        else:
            JOBS[key] = {"status": "error", "error": str(exc)[:300], "at": time.time()}


@app.post("/api/live/me")
def live_me(req: LiveReq) -> dict[str, Any]:
    me = verify_token(req.access_token)
    get_report_store().remember_user(me["user_id"], me["display_name"])
    group, _, people, count = resolve(me, req.group_id, None)
    return {
        "display_name": me["display_name"],
        "group_id": group,
        "prefix_mode": prefix_mode(),
        "participants": people,
        "message_count": count,
    }


@app.post("/api/live/card")
def live_card_ep(req: LiveReq) -> dict[str, Any]:
    me = verify_token(req.access_token)
    group, viewer, people, count = resolve(me, req.group_id, req.persona)
    mode = req.mode if req.mode in ("away", "recent") else "away"
    since = get_report_store().last_opened_ms(me["user_id"], group, viewer) if mode == "away" else None
    lang = (people.get(viewer) if prefix_mode() and req.persona else req.lang) or "ko"
    lang = lang if lang in ("ko", "ja", "en", "zh") else "en"
    key = (group, viewer, lang, mode, count, since)
    job = JOBS.get(key)
    if job is not None and (job["status"] == "error" or job.get("stale")) and time.time() - job["at"] > RETRY_AFTER:
        job = None
    if job is None:
        JOBS[key] = {"status": "running", "at": time.time()}
        kw = dict(
            db=webhook.get_store(),
            group_id=group,
            viewer=viewer,
            names=get_report_store().known_names(),
            lang=lang,
            last_opened_ts=since,
            mode=mode,
            prefix_mode=prefix_mode(),
        )
        threading.Thread(target=_run_card_job, args=(key, kw), daemon=True).start()
        job = JOBS[key]
    return {**{k: v for k, v in job.items() if k != "at"}, "group_id": group, "viewer": viewer}


@app.post("/api/live/opened")
def live_opened(req: LiveReq) -> dict[str, bool]:
    me = verify_token(req.access_token)
    group, viewer, _, _ = resolve(me, req.group_id, req.persona)
    get_report_store().record_open(me["user_id"], group, viewer)
    return {"ok": True}


# ---- 시연용 화면 및 로컬 전용 API ----
DEMO: dict[str, Any] = {"status": "idle", "group_id": None, "cards": {}, "progress": "", "at": None}


def group_messages(group_id: str) -> list[dict[str, Any]]:
    rows = webhook.get_store().load_rows(group_id)
    msgs = live_card.build_messages(rows, get_report_store().known_names(), prefix_mode())
    for m in msgs:
        m["hedges"] = live_card.hedge_phrases(m["text"])
    return msgs


def tunnel_info() -> dict[str, Any] | None:
    path = os.path.join(get_log_dir(), "tunnel.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    urls = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", text)
    return {"url": urls[-1], "log_modified": os.path.getmtime(path)} if urls else None


def _query_ollama_status() -> dict[str, Any]:
    try:
        tags = requests.get(f"{live_card.HOST}/api/tags", timeout=2).json()
        ps = requests.get(f"{live_card.HOST}/api/ps", timeout=2).json()
        return {
            "up": True,
            "has_model": any(m["name"] == live_card.MODEL for m in tags.get("models", [])),
            "loaded": [
                {
                    "name": m["name"],
                    "vram_mb": round(m.get("size_vram", 0) / 2**20),
                    "expires_at": m.get("expires_at"),
                }
                for m in ps.get("models", [])
            ],
        }
    except (requests.RequestException, ValueError):
        return {"up": False, "loaded": []}


@app.get("/api/demo/status")
def demo_status() -> dict[str, Any]:
    msg_store = webhook.get_store()
    groups = msg_store.group_summaries()
    latest = msg_store.latest_group()
    recent = group_messages(latest)[-6:] if latest else []
    env = {
        k: bool(os.environ.get(k))
        for k in ("LINE_CHANNEL_SECRET", "LINE_LOGIN_CHANNEL_ID", "LIFF_ID_LIVE", "LIFF_ID_CARD")
    }
    return {
        "model": live_card.MODEL,
        "ollama": _query_ollama_status(),
        "groups": groups,
        "recent": recent,
        "card_opens": get_report_store().count_card_opens(),
        "prefix_mode": prefix_mode(),
        "env": env,
        "tunnel": tunnel_info(),
        "now": time.time(),
        "demo": {k: v for k, v in DEMO.items() if k != "cards"},
        "jobs": len(JOBS),
    }


def _warm(group_id: str) -> None:
    live_card.clear_caches()
    try:
        people = live_card.participants(group_messages(group_id))
        cards: dict[str, Any] = {}
        msg_store = webhook.get_store()
        names = get_report_store().known_names()
        for name, lang in people.items():
            DEMO["progress"] = f"{name} 카드 만드는 중 ({len(cards) + 1}/{len(people)})"
            try:
                with LLM_LOCK:
                    cards[name] = live_card.make_card(
                        db=msg_store,
                        group_id=group_id,
                        viewer=name,
                        names=names,
                        lang=lang,
                        mode="recent",
                        prefix_mode=prefix_mode(),
                    )
                LAST_GOOD[(group_id, name, lang, "recent")] = cards[name]
            except Exception as exc:  # noqa: BLE001
                cards[name] = {"viewer": name, "lang": lang, "error": str(exc)[:300]}
            DEMO["cards"] = dict(cards)
        DEMO.update(status="done", progress=f"{len(cards)}명 완료", at=time.time())
    except Exception as exc:  # noqa: BLE001
        DEMO.update(status="error", progress=str(exc)[:300], at=time.time())


@app.post("/api/demo/warm")
def demo_warm() -> dict[str, Any]:
    """최신 그룹의 참여자 전원 카드를 미리 생성한다."""
    if DEMO["status"] == "running":
        return {k: v for k, v in DEMO.items() if k != "cards"}
    latest = webhook.get_store().latest_group()
    if not latest:
        raise HTTPException(404, "저장된 그룹 메시지가 없습니다")
    DEMO.update(status="running", group_id=latest, cards={}, progress="시작", at=time.time())
    threading.Thread(target=_warm, args=(latest,), daemon=True).start()
    return {k: v for k, v in DEMO.items() if k != "cards"}


@app.get("/api/demo/cards")
def demo_cards() -> dict[str, Any]:
    group = DEMO["group_id"] or webhook.get_store().latest_group()
    msgs = group_messages(group)[-live_card.RECENT:] if group else []
    return {
        "group_id": group,
        "status": DEMO["status"],
        "progress": DEMO["progress"],
        "at": DEMO["at"],
        "participants": live_card.participants(msgs) if msgs else {},
        "messages": msgs,
        "cards": DEMO["cards"],
    }


@app.post("/api/demo/reset")
def demo_reset() -> dict[str, Any]:
    """리허설 기록 정리: 두 DB를 백업한 뒤 카드 열람 시각과 작업 캐시만 비운다."""
    backup_dir = os.path.join(get_log_dir(), "backup_" + time.strftime("%Y%m%d_%H%M%S"))
    os.makedirs(backup_dir, exist_ok=True)
    msg_store = webhook.get_store()
    msg_db_name = os.path.basename(getattr(msg_store, "path", "core_messages.db"))
    msg_store.backup_to(os.path.join(backup_dir, msg_db_name))
    report_store = get_report_store()
    report_store.backup_to(os.path.join(backup_dir, os.path.basename(report_store.path)))
    cleared = report_store.clear_card_opens()
    JOBS.clear()
    LAST_GOOD.clear()
    DEMO.update(status="idle", group_id=None, cards={}, progress="", at=None)
    return {"ok": True, "backup": backup_dir, "card_opens_cleared": cleared}


def _load_json_safe(path: str | os.PathLike[str]) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


@app.get("/api/demo/eval")
def demo_eval(run: str | None = None) -> dict[str, Any]:
    runs: dict[str, tuple[dict[str, Any], float]] = {}
    for p in glob.glob(str(REPO_ROOT / "eval_runs" / "*" / "compare.json")):
        data = _load_json_safe(p)
        if data is not None:
            runs[os.path.basename(os.path.dirname(p))] = (data, os.path.getmtime(p))
    if not runs:
        raise HTTPException(404, "eval_runs에 compare.json이 없습니다 (eval_tools/run_eval.py --compare 먼저)")
    name = run if run in runs else max(runs, key=lambda k: (len(runs[k][0]["rows"]), runs[k][1]))
    listing = [
        {"name": k, "rows": len(v[0]["rows"]), "modified": v[1]}
        for k, v in sorted(runs.items(), key=lambda kv: -kv[1][1])
    ]
    return {"run": name, "runs": listing, "path": f"eval_runs/{name}/compare.json", **runs[name][0]}


def _latest_summary(prefix: str) -> dict[str, Any] | None:
    found: list[tuple[float, str, dict[str, Any]]] = []
    for p in glob.glob(str(REPO_ROOT / "eval_runs" / f"{prefix}*" / "summary.json")):
        data = _load_json_safe(p)
        if data is not None:
            found.append((os.path.getmtime(p), os.path.basename(os.path.dirname(p)), data))
    if not found:
        return None
    _, name, data = max(found, key=lambda x: x[0])
    return {"run": name, "path": f"eval_runs/{name}/summary.json", **data}


@app.get("/api/demo/experiments")
def demo_experiments() -> dict[str, Any]:
    return {
        "hedge": _latest_summary("hedge_builtin_") or _latest_summary("hedge_"),
        "translate": _latest_summary("translate_"),
        "topic": _latest_summary("topic_"),
    }


# ---- 듀얼 모니터 쇼케이스 동기화 및 실시간 Ollama 스트림 API ----
SHOWCASE_LOCK = threading.Lock()
SHOWCASE_SUBS: set[queue.Queue[str]] = set()
SHOWCASE_STATE: dict[str, Any] = {
    "type": "STATE",
    "mode": "screensaver",
    "act": 0,
    "actTitle": "Screensaver",
    "elapsedMs": 0,
    "durationMs": 90000,
    "ts": 0,
}


def _showcase_broadcast(evt: dict[str, Any]) -> None:
    data = json.dumps(evt, ensure_ascii=False)
    with SHOWCASE_LOCK:
        if evt.get("type") != "CONTROL":
            SHOWCASE_STATE.update(evt)
        dead: list[queue.Queue[str]] = []
        for q in list(SHOWCASE_SUBS):
            try:
                q.put_nowait(data)
            except queue.Full:
                dead.append(q)
        for q in dead:
            SHOWCASE_SUBS.discard(q)


@app.post("/api/demo/showcase/sync")
async def demo_showcase_sync(req: Request) -> dict[str, Any]:
    body = await req.body()
    if len(body) > MAX_BODY:
        raise HTTPException(413, "too large")
    try:
        evt = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "bad json") from exc
    if not isinstance(evt, dict):
        raise HTTPException(400, "object expected")
    _showcase_broadcast(evt)
    return {"ok": True, "subscribers": len(SHOWCASE_SUBS)}


@app.get("/api/demo/showcase/state")
def demo_showcase_state() -> dict[str, Any]:
    with SHOWCASE_LOCK:
        return dict(SHOWCASE_STATE)


@app.get("/api/demo/showcase/events")
def demo_showcase_events() -> StreamingResponse:
    q: queue.Queue[str] = queue.Queue(maxsize=128)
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

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _inject_latest_benchmarks(bm: dict[str, Any]) -> None:
    for pat in ("models_dev*", "models_poc*"):
        files = sorted(
            glob.glob(str(REPO_ROOT / "eval_runs" / pat / "models.json")),
            key=os.path.getmtime,
            reverse=True,
        )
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
                        **{
                            k: (r.get("overall") or {}).get(k, {}).get("mean")
                            for k in ("status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "seconds")
                        },
                    }
                    for r in mj["rows"]
                    if r.get("overall")
                ]
                break

    ab_files = sorted(
        glob.glob(str(REPO_ROOT / "eval_runs" / "ablation_*" / "ablation_rules.json")),
        key=os.path.getmtime,
        reverse=True,
    )
    if ab_files:
        aj = _load_json_safe(ab_files[0])
        if aj and aj.get("rows"):
            bm["rule_ablation_model"] = aj.get("meta", {}).get("model")
            bm["rule_ablation"] = [
                {
                    "condition": r["condition"],
                    **{
                        k: (r.get("overall") or {}).get(k, {}).get("mean")
                        for k in ("status_acc", "critical_mislabel", "hedge_confirmed", "recall")
                    },
                }
                for r in aj["rows"]
                if r.get("overall")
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


@app.get("/api/demo/showcase/bundle")
def demo_showcase_bundle() -> dict[str, Any]:
    """듀얼 모니터 쇼케이스용 통합 번들(시나리오, 규칙 트레이스, 최신 벤치마크)."""
    bundle = _load_json_safe(REPO_ROOT / "demo" / "showcase_bundle.json") or {"meta": {}, "benchmarks": {}}
    bundle.setdefault("meta", {})["model"] = live_card.MODEL
    _inject_latest_benchmarks(bundle.setdefault("benchmarks", {}))
    return bundle


LIVE_STREAM_LOCK = threading.Lock()


@app.post("/api/demo/showcase/live-stream")
def demo_showcase_live_stream() -> Any:
    """로컬 Ollama 스트리밍(thinking, JSON 토큰, 규칙 엔진 로그)을 SSE로 중계한다."""
    if LIVE_STREAM_LOCK.locked():
        return JSONResponse({"detail": "live-stream already running"}, status_code=409)
    bundle = _load_json_safe(REPO_ROOT / "demo" / "showcase_bundle.json") or {}
    scen = bundle.get("scenario") or {}
    parts = scen.get("participants", {})
    win = scen.get("messages", [])
    conv = {
        "participants": parts,
        "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win],
    }

    def gen():
        def send(obj: dict[str, Any]) -> str:
            return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"

        if not LIVE_STREAM_LOCK.acquire(blocking=False):
            yield send({"type": "error", "message": "live-stream already running"})
            return
        t0 = time.time()
        resp = None
        try:
            yield send({"type": "start", "model": live_card.MODEL, "think": True, "messages": len(win), "ts": t0})
            prompt = live_card.build_prompt(conv)
            sys_msg = live_card.SYSTEM_V3 + extractor.THINK_BRIEF
            body: dict[str, Any] = {
                "model": live_card.MODEL,
                "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
                "format": live_card.Result3.model_json_schema(),
                "stream": True,
                "keep_alive": extractor.KEEP_ALIVE,
                "options": {"temperature": 0, "seed": 1, "num_ctx": 8192, "num_predict": 4096},
            }
            if live_card.MODEL not in extractor._NO_THINK_MODELS:
                body["think"] = True
            raw_parts: list[str] = []
            with LLM_LOCK:
                resp = requests.post(f"{live_card.HOST}/api/chat", json=body, stream=True, timeout=180)
                if resp.status_code == 400 and "think" in body:
                    resp.close()
                    extractor._NO_THINK_MODELS.add(live_card.MODEL)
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
                        yield send(
                            {
                                "type": "llm_done",
                                "seconds": round(time.time() - t0, 2),
                                "eval_count": chunk.get("eval_count"),
                                "prompt_eval_count": chunk.get("prompt_eval_count"),
                            }
                        )
            raw = "".join(raw_parts)
            items = [live_card.Item(**it.model_dump()) for it in live_card.Result3.model_validate_json(raw).items]
            valid_ids = {m["id"] for m in win}
            for it in items:
                it.evidence_ids = [e for e in it.evidence_ids if e in valid_ids]
            rules_log = live_card.apply_rules(items, conv)
            rules_log += live_card.card_rules(items, win)
            items = live_card.dedup_and_align(items, win)
            for name, lang in parts.items():
                for uq in live_card.unanswered_to(win, name, lang if lang in live_card.UNANSWERED else "en"):
                    rules_log.append(f"UNANSWERED #{uq['evidence'][0]}: {name} 미답 질문 복구")
            for rl in rules_log:
                yield send({"type": "rule", "line": rl})
            yield send(
                {
                    "type": "done",
                    "items": [it.model_dump() for it in items],
                    "rules_log": rules_log,
                    "seconds": round(time.time() - t0, 2),
                }
            )
        except Exception as exc:  # noqa: BLE001
            yield send({"type": "error", "message": str(exc)[:300]})
        finally:
            if resp is not None:
                try:
                    resp.close()
                except Exception:  # noqa: BLE001
                    pass
            LIVE_STREAM_LOCK.release()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


app.mount("/demo", StaticFiles(directory=str(REPO_ROOT / "demo"), html=True), name="demo")
app.mount("/liff", StaticFiles(directory=str(REPO_ROOT / "liff"), html=True), name="liff")
