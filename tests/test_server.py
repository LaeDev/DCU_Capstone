"""core.server(LIFF, WebGPU 보고, 정적 파일, 웹훅 통합) 자체 검사.

실행: python -X utf8 -m unittest tests/test_server.py -v
"""
import json
import os
import shutil
import tempfile
import unittest

from fastapi.testclient import TestClient

from core import server, webhook


class LiffServerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="lifftest_")
        self._orig_env = {
            k: os.environ.get(k)
            for k in ("LINE_CHANNEL_SECRET", "LIFF_ID_CARD", "LIFF_ID_WEBGPU", "LIFF_ID_LIVE", "CORE_LOG_DIR")
        }
        os.environ["LINE_CHANNEL_SECRET"] = "test"
        os.environ["LIFF_ID_CARD"] = "card-id"
        os.environ["LIFF_ID_WEBGPU"] = "gpu-id"
        os.environ["LIFF_ID_LIVE"] = "live-id"
        os.environ["CORE_LOG_DIR"] = os.path.join(self.tmp, "logs")
        webhook.SECRET = "test"
        webhook.configure_store(os.path.join(self.tmp, "messages.db"))
        server.configure_report_store(os.path.join(self.tmp, "reports.db"))
        self.c = TestClient(server.app)

    def tearDown(self):
        webhook.configure_store(None)
        server.configure_report_store(None)
        for k, v in self._orig_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_config(self):
        self.assertEqual(
            self.c.get("/api/config").json(),
            {"liff_id_card": "card-id", "liff_id_webgpu": "gpu-id", "liff_id_live": "live-id"},
        )

    def test_report_insert_update_and_limits(self):
        r1 = self.c.post("/api/webgpu-report", json={"webgpu": {"available": True}}).json()
        self.assertTrue(r1["ok"])
        r2 = self.c.post(
            f"/api/webgpu-report?update={r1['id']}",
            json={"webgpu": {"available": True}, "llm": {"ok": True}},
        ).json()
        self.assertEqual(r2["id"], r1["id"])
        rstore = server.get_report_store()
        row = rstore.con.execute("SELECT data FROM webgpu_reports WHERE id=?", (r1["id"],)).fetchone()
        self.assertTrue(json.loads(row[0])["llm"]["ok"])
        rstore.con.execute("UPDATE webgpu_reports SET received_at=received_at-7200 WHERE id=?", (r1["id"],))
        rstore.con.commit()
        r3 = self.c.post(f"/api/webgpu-report?update={r1['id']}", json={"x": 1}).json()
        self.assertNotEqual(r3["id"], r1["id"])  # 1시간 지난 보고는 덮어쓰지 않고 새로 저장
        self.assertEqual(self.c.post("/api/webgpu-report", content=b"[1]").status_code, 400)
        self.assertEqual(self.c.post("/api/webgpu-report", content=b"{").status_code, 400)
        self.assertEqual(self.c.post("/api/webgpu-report", content=b"{" + b" " * 100_001 + b"}").status_code, 413)

    def test_static_pages_and_webhook_still_mounted(self):
        for path in ("/liff/card.html", "/liff/webgpu.html", "/liff/cards.json", "/liff/"):
            self.assertEqual(self.c.get(path).status_code, 200, path)
        self.assertEqual(self.c.post("/callback", content=b"{}", headers={"x-line-signature": "bad"}).status_code, 400)
        self.assertIn("stored", self.c.get("/stats").json())

    def test_cards_json_consistent(self):
        data = self.c.get("/liff/cards.json").json()
        ids = {m["id"] for m in data["messages"]}
        for name, persona in data["personas"].items():
            self.assertIn(persona["lang"], ("ko", "ja", "en"))
            for section in persona["sections"]:
                for item in section["items"]:
                    self.assertIn(item["status"], ("confirmed", "open", "hold", "check"))
                    self.assertTrue(set(item["evidence"]) <= ids, (name, item["evidence"]))

    def test_demo_reset_backs_up_both_stores_and_preserves_messages(self):
        webhook.get_store().insert_message("E1", "G1", "U1", "M1", "안녕", 1000, False, None)
        server.get_report_store().record_open("U1", "G1", "민수")
        resp = self.c.post("/api/demo/reset")
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["card_opens_cleared"], 1)
        self.assertTrue(os.path.exists(os.path.join(payload["backup"], "messages.db")))
        self.assertTrue(os.path.exists(os.path.join(payload["backup"], "reports.db")))
        # 메시지는 보존되고 card_opens만 초기화된다.
        self.assertEqual(webhook.get_store().stats()["stored"], 1)
        self.assertEqual(server.get_report_store().count_card_opens(), 0)


if __name__ == "__main__":
    unittest.main()
