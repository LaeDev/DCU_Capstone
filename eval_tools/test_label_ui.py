"""eval_tools/label_ui.py 자체 검사 (임시 eval_data 사용).  실행: python -m unittest eval_tools/test_label_ui.py -v"""
import csv
import os
import shutil
import sys
import tempfile
import unittest

from fastapi.testclient import TestClient

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import assign  # noqa: E402
import label_ui  # noqa: E402
from common import load, paths, save  # noqa: E402

REPO = os.path.dirname(HERE)


class LabelUiTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="lblui_")
        p = paths(self.root)
        os.makedirs(p["scen"], exist_ok=True)
        os.makedirs(p["labels"], exist_ok=True)
        conv = load(os.path.join(REPO, "sample_conversation.json"))
        rows = assign.assignments(6)
        with open(os.path.join(p["root"], "assignments.csv"), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        for r in rows:
            sc = {
                "scenario_id": r["scenario_id"],
                "creator": r["creator"],
                "topic": conv["description"],
                "participants": conv["participants"],
                "messages": conv["messages"][:6],
                "items": [{"gid": "I1", "anchor_ids": [101, 102, 103, 105], "description": "1인 예산 상한"}],
                "hedges": [{"message_id": 104, "expression": "lol"}],
            }
            save(sc, os.path.join(p["scen"], r["scenario_id"] + ".json"))
        self.rows = rows
        self.c = TestClient(label_ui.create_app(self.root))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_blind_access_save_validate_and_progress(self):
        self.assertEqual(self.c.get("/").status_code, 200)
        # S001은 한형빈 작성, 김기범·정서현 표시 배정
        r1 = self.rows[0]
        creator, a1, a2 = r1["creator"], r1["annotator_1"], r1["annotator_2"]
        # 작성자는 자기 시나리오 접근 403 차단
        self.assertEqual(self.c.get(f"/api/scenario/{r1['scenario_id']}", params={"annotator": creator}).status_code, 403)
        # 배정 목록에 자기 작성 시나리오는 나오지 않음
        assigned_a1 = self.c.get("/api/assigned", params={"annotator": a1}).json()
        self.assertEqual(assigned_a1["total"], 4)
        self.assertTrue(all(x["scenario_id"] != self.rows[2]["scenario_id"] for x in assigned_a1["scenarios"]))
        # 불완전한 라벨 저장은 400 거부
        bad = self.c.post(f"/api/label/{r1['scenario_id']}", json={"annotator": a1, "labels": {"I1": {"type": "bad", "status": "확정", "target": "(없음)"}}})
        self.assertEqual(bad.status_code, 400)
        # 정상 저장 후 블라인드 유지 확인: a2가 열 때 a1 라벨이 노출되지 않아야 함
        ok1 = self.c.post(f"/api/label/{r1['scenario_id']}", json={"annotator": a1, "labels": {"I1": {"type": "decision", "status": "확정", "target": "(없음)"}}})
        self.assertEqual(ok1.status_code, 200)
        view_a2 = self.c.get(f"/api/scenario/{r1['scenario_id']}", params={"annotator": a2}).json()
        self.assertEqual(view_a2["my_label"]["labels"], {})
        # 두 번째 표시자도 저장하면 진행 현황에서 both_labeled = 1 및 카파 집계
        ok2 = self.c.post(f"/api/label/{r1['scenario_id']}", json={"annotator": a2, "labels": {"I1": {"type": "decision", "status": "확정", "target": "(없음)"}}})
        self.assertEqual(ok2.status_code, 200)
        prog = self.c.get("/api/progress").json()
        self.assertEqual(prog["both_labeled"], 1)
        self.assertEqual(prog["by_member"][a1]["done"], 1)
        self.assertEqual(prog["by_member"][a2]["done"], 1)
        self.assertIn("status", prog["kappa"])


if __name__ == "__main__":
    unittest.main()
