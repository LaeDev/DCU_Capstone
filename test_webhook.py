"""poc1_webhook 및 db_store 자체 검사 (서명·빈 시크릿 차단·중복 폐기·재전송·역순 timestamp·인용 답장).
실행: python -m unittest test_webhook.py -v
"""
import base64
import hashlib
import hmac
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="whtest_")
os.environ.setdefault("POC1_DB", os.path.join(TMP, "wh_messages.db"))
os.environ.setdefault("LINE_CHANNEL_SECRET", "unit-secret")

from fastapi.testclient import TestClient  # noqa: E402
import db_store  # noqa: E402
import live_card as L  # noqa: E402
import poc1_webhook as W  # noqa: E402


def sign(body: bytes, secret: str) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


class WebhookAndStoreTest(unittest.TestCase):
    def setUp(self):
        self.c = TestClient(W.app)
        W.SECRET = "unit-secret"

    def test_empty_secret_rejects_forged_signature(self):
        orig_env = os.environ.get("LINE_CHANNEL_SECRET")
        try:
            W.SECRET = ""
            os.environ["LINE_CHANNEL_SECRET"] = ""
            body = b'{"events":[]}'
            # 빈 키로 만든 서명도 거부해야 한다
            forged = sign(body, "")
            self.assertFalse(W.verify(body, forged))
            self.assertEqual(self.c.post("/callback", content=body, headers={"x-line-signature": forged}).status_code, 400)
        finally:
            if orig_env is not None:
                os.environ["LINE_CHANNEL_SECRET"] = orig_env
            W.SECRET = "unit-secret"

    def test_redelivery_duplicate_out_of_order_and_quote(self):
        events = [
            # 일부러 ts 역순으로 재전송 도착하는 상황
            {"type": "message", "webhookEventId": "WE2", "timestamp": 2000,
             "deliveryContext": {"isRedelivery": True},
             "source": {"groupId": "GWH", "userId": "U2"},
             "message": {"type": "text", "id": "MID2", "text": "네 확인했어요", "quotedMessageId": "MID1"}},
            {"type": "message", "webhookEventId": "WE1", "timestamp": 1000,
             "deliveryContext": {"isRedelivery": False},
             "source": {"groupId": "GWH", "userId": "U1"},
             "message": {"type": "text", "id": "MID1", "text": "자료 확인했나요?"}},
            {"type": "message", "webhookEventId": "WE_STICKER", "timestamp": 1500,
             "source": {"groupId": "GWH", "userId": "U1"},
             "message": {"type": "sticker", "id": "STK1"}},
        ]
        body = json.dumps({"events": events}).encode("utf-8")
        r = self.c.post("/callback", content=body, headers={"x-line-signature": sign(body, "unit-secret")})
        self.assertEqual(r.status_code, 200)
        # 같은 이벤트 재전송 -> 중복 폐기
        r2 = self.c.post("/callback", content=body, headers={"x-line-signature": sign(body, "unit-secret")})
        self.assertEqual(r2.status_code, 200)
        st = self.c.get("/stats").json()
        self.assertGreaterEqual(st["duplicates_dropped"], 2)
        self.assertGreaterEqual(st["redelivered_stored"], 1)
        # timestamp 정렬 + quotedMessageId -> reply_to 연결 확인
        msgs = L.build_messages(L.load_rows(W.DB, "GWH"), {"U1": "민수", "U2": "Yuki"}, prefix_mode=False)
        self.assertEqual([m["text"] for m in msgs], ["자료 확인했나요?", "네 확인했어요"])
        self.assertEqual(msgs[1]["reply_to"], msgs[0]["id"])

    def test_sqlite_store_abstraction_and_pg_schema_exists(self):
        store = db_store.open_message_store(os.path.join(TMP, "store_test.db"))
        self.assertTrue(store.insert_message("E1", "G1", "U1", "M1", "안녕", 100, False, None))
        self.assertFalse(store.insert_message("E1", "G1", "U1", "M1", "안녕", 100, True, None))  # 중복 폐기
        self.assertTrue(store.insert_message("E2", "G1", "U2", "M2", "답장", 200, True, "M1"))
        st = store.stats()
        self.assertEqual((st["stored"], st["redelivered_stored"]), (2, 1))
        rows = store.load_rows("G1")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][5], "M1")
        store.close()
        with open(os.path.join(REPO, "schema_postgres.sql"), encoding="utf-8") as fh:
            ddl = fh.read()
        self.assertIn("CREATE TABLE IF NOT EXISTS messages", ddl)
        self.assertIn("quoted_message_id", ddl)


if __name__ == "__main__":
    unittest.main()
