"""LINE Messaging API 웹훅 수신기. 단독 실행 시 `uvicorn core.webhook:app --port 8000`."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
from typing import Any, Sequence

from fastapi import APIRouter, BackgroundTasks, FastAPI, Header, HTTPException, Request

from core.db_store import MessageStore, open_message_store

SECRET: str = os.environ.get("LINE_CHANNEL_SECRET", "")

_STORE_LOCK = threading.Lock()
# 모듈 임포트만으로 로컬에 .db 파일이 생기지 않도록 첫 요청 시점에 지연 초기화한다.
_store: MessageStore | None = None
dup_count: int = 0


def get_store() -> MessageStore:
    global _store
    with _STORE_LOCK:
        if _store is None:
            _store = open_message_store()
        return _store


def configure_store(
    target: MessageStore | str | os.PathLike[str] | None = None,
) -> MessageStore | None:
    global _store, dup_count
    with _STORE_LOCK:
        if _store is not None:
            try:
                _store.close()
            except Exception:  # noqa: BLE001
                pass
            _store = None
        dup_count = 0
        if target is None:
            return None
        _store = target if isinstance(target, MessageStore) else open_message_store(target)
        return _store


def verify(body: bytes, sig: str | None) -> bool:
    """채널 시크릿이 비어 있으면 빈 키 HMAC 위조를 막기 위해 무조건 거부한다."""
    secret = SECRET or os.environ.get("LINE_CHANNEL_SECRET", "")
    if not secret or not sig:
        return False
    mac = hmac.new(secret.encode(), body, hashlib.sha256).digest()
    return hmac.compare_digest(base64.b64encode(mac).decode(), sig)


def store(events: Sequence[dict[str, Any]]) -> None:
    global dup_count
    msg_store = get_store()
    for event in events:
        if event.get("type") != "message":
            continue
        message = event.get("message") or {}
        if message.get("type") != "text":
            continue
        source = event.get("source") or {}
        inserted = msg_store.insert_message(
            webhook_event_id=event["webhookEventId"],
            group_id=source.get("groupId"),
            user_id=source.get("userId"),
            message_id=message["id"],
            text=message["text"],
            ts=event["timestamp"],
            is_redelivery=bool((event.get("deliveryContext") or {}).get("isRedelivery", False)),
            quoted_message_id=message.get("quotedMessageId"),
        )
        if not inserted:
            with _STORE_LOCK:
                dup_count += 1


router = APIRouter()


@router.post("/callback")
async def callback(
    req: Request,
    bg: BackgroundTasks,
    x_line_signature: str | None = Header(None),
) -> str:
    body = await req.body()
    if not verify(body, x_line_signature):
        raise HTTPException(400, "bad signature")
    payload = json.loads(body)
    # LINE 웹훅 타임아웃을 피하기 위해 DB 쓰기는 백그라운드로 넘기고 즉시 200을 응답한다.
    bg.add_task(store, payload.get("events", []))
    return "OK"


@router.get("/stats")
def stats() -> dict[str, Any]:
    base = get_store().stats()
    with _STORE_LOCK:
        dropped = dup_count
    return {
        "stored": base["stored"],
        "duplicates_dropped": dropped,
        "redelivered_stored": base["redelivered_stored"],
        "by_group": base["by_group"],
    }


app = FastAPI(title="CORE LINE Webhook")
app.include_router(router)
