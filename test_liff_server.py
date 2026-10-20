"""liff_server 자체 검사.  실행: python -m unittest test_liff_server.py -v (저장소 폴더에서)"""
import json
import os
import tempfile
import unittest

# 실제 보고 DB를 건드리지 않도록 임시 DB를 쓴다
os.environ["LIFF_REPORT_DB"] = os.path.join(tempfile.mkdtemp(prefix="lifftest_"), "reports.db")
os.environ.setdefault("LINE_CHANNEL_SECRET", "test")
os.environ["LIFF_ID_CARD"] = "card-id"
os.environ["LIFF_ID_WEBGPU"] = "gpu-id"
os.environ["LIFF_ID_LIVE"] = "live-id"

from fastapi.testclient import TestClient  # noqa: E402

import liff_server  # noqa: E402

c = TestClient(liff_server.app)


class LiffServer(unittest.TestCase):
    def test_config(self):
        self.assertEqual(c.get("/api/config").json(), {"liff_id_card": "card-id", "liff_id_webgpu": "gpu-id", "liff_id_live": "live-id"})

    def test_report_insert_update_and_limits(self):
        r1 = c.post("/api/webgpu-report", json={"webgpu": {"available": True}}).json()
        self.assertTrue(r1["ok"])
        r2 = c.post(f"/api/webgpu-report?update={r1['id']}", json={"webgpu": {"available": True}, "llm": {"ok": True}}).json()
        self.assertEqual(r2["id"], r1["id"])
        row = liff_server.rcon.execute("SELECT data FROM webgpu_reports WHERE id=?", (r1["id"],)).fetchone()
        self.assertTrue(json.loads(row[0])["llm"]["ok"])
        liff_server.rcon.execute("UPDATE webgpu_reports SET received_at=received_at-7200 WHERE id=?", (r1["id"],))
        r3 = c.post(f"/api/webgpu-report?update={r1['id']}", json={"x": 1}).json()
        self.assertNotEqual(r3["id"], r1["id"])  # 1시간 지난 보고는 덮어쓰지 않고 새로 저장
        self.assertEqual(c.post("/api/webgpu-report", content=b"[1]").status_code, 400)
        self.assertEqual(c.post("/api/webgpu-report", content=b"{").status_code, 400)
        self.assertEqual(c.post("/api/webgpu-report", content=b"{" + b" " * 100_001 + b"}").status_code, 413)

    def test_static_pages_and_webhook_still_mounted(self):
        for p in ("/liff/card.html", "/liff/webgpu.html", "/liff/cards.json", "/liff/"):
            self.assertEqual(c.get(p).status_code, 200, p)
        self.assertEqual(c.post("/callback", content=b"{}", headers={"x-line-signature": "bad"}).status_code, 400)
        self.assertIn("stored", c.get("/stats").json())

    def test_cards_json_consistent(self):
        d = c.get("/liff/cards.json").json()
        ids = {m["id"] for m in d["messages"]}
        for name, p in d["personas"].items():
            self.assertIn(p["lang"], ("ko", "ja", "en"))
            for s in p["sections"]:
                for it in s["items"]:
                    self.assertIn(it["status"], ("confirmed", "open", "hold", "check"))
                    self.assertTrue(set(it["evidence"]) <= ids, (name, it["evidence"]))


if __name__ == "__main__":
    unittest.main()
