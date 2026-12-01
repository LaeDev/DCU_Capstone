"""core.webhook 및 core.db_store 자체 검사(서명, 빈 시크릿 차단, 중복 폐기, 재전송, 역순 ts, 인용 답장).

실행: python -X utf8 -m unittest tests/test_webhook.py -v
"""
import base64
import hashlib
import hmac
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from core import db_store, live_card as L, webhook as W

REPO = Path(__file__).resolve().parent.parent


def sign(body: bytes, secret: str) -> str:
    return base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()


class WebhookAndStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="whtest_")
        self._orig_secret = W.SECRET
        self._orig_env = os.environ.get("LINE_CHANNEL_SECRET")
        W.SECRET = "unit-secret"
        os.environ["LINE_CHANNEL_SECRET"] = "unit-secret"
        self.store = W.configure_store(os.path.join(self.tmp, "wh_messages.db"))
        self.c = TestClient(W.app)

    def tearDown(self):
        W.configure_store(None)
        W.SECRET = self._orig_secret
        if self._orig_env is None:
            os.environ.pop("LINE_CHANNEL_SECRET", None)
        else:
            os.environ["LINE_CHANNEL_SECRET"] = self._orig_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_empty_secret_rejects_forged_signature(self):
        W.SECRET = ""
        os.environ["LINE_CHANNEL_SECRET"] = ""
        body = b'{"events":[]}'
        forged = sign(body, "")
        self.assertFalse(W.verify(body, forged))
        self.assertEqual(self.c.post("/callback", content=body, headers={"x-line-signature": forged}).status_code, 400)

    def test_redelivery_duplicate_out_of_order_and_quote(self):
        events = [
            # ts 역순으로 재전송 도착하는 상황
            {
                "type": "message",
                "webhookEventId": "WE2",
                "timestamp": 2000,
                "deliveryContext": {"isRedelivery": True},
                "source": {"groupId": "GWH", "userId": "U2"},
                "message": {"type": "text", "id": "MID2", "text": "네 확인했어요", "quotedMessageId": "MID1"},
            },
            {
                "type": "message",
                "webhookEventId": "WE1",
                "timestamp": 1000,
                "deliveryContext": {"isRedelivery": False},
                "source": {"groupId": "GWH", "userId": "U1"},
                "message": {"type": "text", "id": "MID1", "text": "자료 확인했나요?"},
            },
            {
                "type": "message",
                "webhookEventId": "WE_STICKER",
                "timestamp": 1500,
                "source": {"groupId": "GWH", "userId": "U1"},
                "message": {"type": "sticker", "id": "STK1"},
            },
        ]
        body = json.dumps({"events": events}).encode("utf-8")
        r = self.c.post("/callback", content=body, headers={"x-line-signature": sign(body, "unit-secret")})
        self.assertEqual(r.status_code, 200)
        # 같은 이벤트 재전송 -> 중복 폐기
        r2 = self.c.post("/callback", content=body, headers={"x-line-signature": sign(body, "unit-secret")})
        self.assertEqual(r2.status_code, 200)
        st = self.c.get("/stats").json()
        self.assertEqual(st["stored"], 2)
        self.assertEqual(st["duplicates_dropped"], 2)
        self.assertEqual(st["redelivered_stored"], 1)
        # webhook이 db_store를 직접 사용하는지 검증(MessageStore 그대로 전달 가능)
        msgs = L.build_messages(L.load_rows(W.get_store(), "GWH"), {"U1": "민수", "U2": "Yuki"}, prefix_mode=False)
        self.assertEqual([m["text"] for m in msgs], ["자료 확인했나요?", "네 확인했어요"])
        self.assertEqual(msgs[1]["reply_to"], msgs[0]["id"])
        self.assertEqual(W.get_store().groups_for_user("U2"), ["GWH"])
        self.assertEqual(W.get_store().latest_group(), "GWH")

    def test_sqlite_store_abstraction_and_pg_schema_exists(self):
        store = db_store.open_message_store(os.path.join(self.tmp, "store_test.db"))
        try:
            self.assertTrue(store.insert_message("E1", "G1", "U1", "M1", "안녕", 100, False, None))
            self.assertFalse(store.insert_message("E1", "G1", "U1", "M1", "안녕", 100, True, None))
            self.assertTrue(store.insert_message("E2", "G1", "U2", "M2", "답장", 200, True, "M1"))
            st = store.stats()
            self.assertEqual((st["stored"], st["redelivered_stored"]), (2, 1))
            rows = store.load_rows("G1")
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][5], "M1")
            self.assertEqual(store.group_summaries(), [{"group_id": "G1", "count": 2, "last_ts": 200}])
            backup_path = os.path.join(self.tmp, "backup", "store_backup.db")
            self.assertTrue(store.backup_to(backup_path))
            self.assertTrue(os.path.exists(backup_path))
        finally:
            store.close()
        ddl = (REPO / "core" / "schema_postgres.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS messages", ddl)
        self.assertIn("quoted_message_id", ddl)


if __name__ == "__main__":
    unittest.main()
