"""LIFF 쇼케이스·WebGPU 테스트 페이지와 LINE 웹훅(poc1_webhook)을 한 서버에서 제공하는 PoC 서버.

실행 (F:\\DCU_Capstone_Env\\env.ps1 적용 후, 저장소 폴더에서):
  $env:LINE_CHANNEL_SECRET = "<Messaging API 채널 시크릿>"
  $env:LIFF_ID_CARD = "<카드 쇼케이스 LIFF ID>";  $env:LIFF_ID_WEBGPU = "<WebGPU 테스트 LIFF ID>"
  python -m uvicorn liff_server:app --port 8000
  cloudflared tunnel --url http://localhost:8000
경로:
  POST /callback            LINE 웹훅 (poc1_webhook 그대로)
  GET  /stats               수신 통계 (poc1_webhook 그대로)
  GET  /liff/card.html      카드 쇼케이스
  GET  /liff/webgpu.html    WebGPU 기기 테스트
  GET  /api/config          페이지가 쓸 LIFF ID
  POST /api/webgpu-report   기기 테스트 결과 저장 (liff_reports.db). 이름·LINE ID 같은 개인 정보는 받지 않는다.
"""
import json
import os
import sqlite3
import time

from fastapi import HTTPException, Request
from fastapi.staticfiles import StaticFiles

from poc1_webhook import app  # /callback, /stats

HERE = os.path.dirname(os.path.abspath(__file__))
REPORT_DB = os.environ.get("LIFF_REPORT_DB", os.path.join(HERE, "liff_reports.db"))
rcon = sqlite3.connect(REPORT_DB, check_same_thread=False)
rcon.execute("CREATE TABLE IF NOT EXISTS webgpu_reports(id INTEGER PRIMARY KEY AUTOINCREMENT, received_at REAL, updated_at REAL, data TEXT)")
rcon.commit()
MAX_BODY = 100_000


@app.get("/api/config")
def config():
    return {"liff_id_card": os.environ.get("LIFF_ID_CARD", ""), "liff_id_webgpu": os.environ.get("LIFF_ID_WEBGPU", "")}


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
    if update is not None:
        cur = rcon.execute("UPDATE webgpu_reports SET data=?, updated_at=? WHERE id=? AND received_at > ?",
                           (text, now, update, now - 3600))  # 같은 기기의 1시간 이내 보고만 갱신
        if cur.rowcount:
            rcon.commit()
            return {"ok": True, "id": update}
    cur = rcon.execute("INSERT INTO webgpu_reports(received_at, updated_at, data) VALUES(?,?,?)", (now, now, text))
    rcon.commit()
    return {"ok": True, "id": cur.lastrowid}


app.mount("/liff", StaticFiles(directory=os.path.join(HERE, "liff"), html=True), name="liff")
