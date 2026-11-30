"""PoC ① — LINE 그룹 메시지 수신 → DB 저장 (누락·중복 확인)

실행:
  pip install fastapi uvicorn
  set LINE_CHANNEL_SECRET=채널시크릿        (PowerShell: $env:LINE_CHANNEL_SECRET="...")
  uvicorn poc1_webhook:app --port 8000
  cloudflared tunnel --url http://localhost:8000   (또는 ngrok http 8000)
  → LINE Developers 콘솔 Webhook URL = https://<터널주소>/callback, Use webhook ON,
    Messaging API 설정에서 '그룹 채팅 참여 허용' ON, 봇을 그룹방에 초대

확인:  http://localhost:8000/stats  → 저장 수 / 중복으로 버린 수
PoC는 빠른 확인을 위해 SQLite를 쓴다. 본 개발에서는 같은 테이블을 PostgreSQL로 옮긴다.
"""
import base64, hashlib, hmac, json, os, sqlite3, threading

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request

SECRET = os.environ.get("LINE_CHANNEL_SECRET", "")
DB = os.path.abspath(os.environ.get("POC1_DB", "poc1_messages.db"))
app = FastAPI()
dup_count = 0
DB_LOCK = threading.Lock()

con = sqlite3.connect(DB, check_same_thread=False)
con.execute("PRAGMA journal_mode=WAL")
con.execute("PRAGMA busy_timeout=5000")
con.execute("""CREATE TABLE IF NOT EXISTS messages(
  webhook_event_id TEXT PRIMARY KEY, group_id TEXT, user_id TEXT,
  message_id TEXT, text TEXT, ts INTEGER, is_redelivery INTEGER,
  quoted_message_id TEXT)""")
if "quoted_message_id" not in {r[1] for r in con.execute("PRAGMA table_info(messages)").fetchall()}:
    con.execute("ALTER TABLE messages ADD COLUMN quoted_message_id TEXT")
con.commit()


def verify(body: bytes, sig: str) -> bool:
    secret = SECRET or os.environ.get("LINE_CHANNEL_SECRET", "")
    if not secret or not sig:
        return False
    mac = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(mac).decode(), sig)


def store(events):
    global dup_count
    with DB_LOCK:
        for e in events:
            if e.get("type") != "message" or e["message"].get("type") != "text":
                continue
            src = e.get("source", {})
            try:
                con.execute(
                    "INSERT INTO messages(webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id) VALUES(?,?,?,?,?,?,?,?)",
                    (e["webhookEventId"], src.get("groupId"), src.get("userId"), e["message"]["id"],
                     e["message"]["text"], e["timestamp"], int(e.get("deliveryContext", {}).get("isRedelivery", False)),
                     e["message"].get("quotedMessageId")))
                con.commit()
            except sqlite3.IntegrityError:
                dup_count += 1  # 재전송된 같은 이벤트 → 버림


@app.post("/callback")
async def callback(req: Request, bg: BackgroundTasks, x_line_signature: str = Header(None)):
    body = await req.body()
    if not verify(body, x_line_signature):
        raise HTTPException(400, "bad signature")
    bg.add_task(store, json.loads(body).get("events", []))  # 즉시 200 응답, 저장은 뒤에서
    return "OK"


@app.get("/stats")
def stats():
    with DB_LOCK:
        n = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        groups = con.execute("SELECT group_id, COUNT(*) FROM messages GROUP BY group_id").fetchall()
        redeliv = con.execute("SELECT COUNT(*) FROM messages WHERE is_redelivery=1").fetchone()[0]
    return {"stored": n, "duplicates_dropped": dup_count, "redelivered_stored": redeliv, "by_group": groups}
