"""run_model_eval.py 및 다중 모델 think 폴백 자체 검사.  실행: python -m unittest eval_tools/test_model_eval.py -v"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from common import save  # noqa: E402
import poc2_v2 as V2  # noqa: E402
import run_model_eval as M  # noqa: E402

CONV = {
    "scenario_id": "S001", "creator": "한형빈", "description": "테스트",
    "participants": {"민수": "ko", "Alex": "en"},
    "messages": [
        {"id": 1, "user": "민수", "text": "예산 10만 원 어때요?"},
        {"id": 2, "user": "Alex", "text": "Agreed, 100k confirmed"},
    ],
    "gold_items": [
        {"gid": "I1", "type": "decision", "status": "확정", "anchor_ids": [1, 2], "note": "예산"},
    ],
    "must_not_be_confirmed_ids": [],
}


class T(unittest.TestCase):
    def test_stratified_dev_files(self):
        files = [f"/d/S{i:03d}.json" for i in (1, 2, 21, 22, 41, 42, 61, 62, 81, 82, 101, 102)]
        got = [os.path.basename(x) for x in M.stratified_dev_files(files, 6)]
        self.assertEqual(got, ["S001.json", "S021.json", "S041.json", "S061.json", "S081.json", "S101.json"])

    def test_think_400_fallback_cached(self):
        V2._NO_THINK_MODELS.discard("non-think-model")
        seen = []

        def fake_post(url, json=None, timeout=None):
            seen.append(dict(json))
            r = mock.Mock()
            if "think" in json:
                r.status_code = 400
                r.text = '"non-think-model" does not support thinking'
                return r
            r.status_code = 200
            r.raise_for_status.return_value = None
            r.json.return_value = {"message": {"content": '{"items": []}'}}
            return r

        with mock.patch.object(V2.requests, "post", side_effect=fake_post):
            out1, _, _ = V2.call_ollama("non-think-model", "s", "u", "http://x", 0)
            out2, _, _ = V2.call_ollama("non-think-model", "s", "u", "http://x", 0)
        self.assertEqual((out1, out2), ('{"items": []}', '{"items": []}'))
        self.assertEqual(len(seen), 3)  # 1st call: 400 with think -> retry without; 2nd call: cached, no think sent
        self.assertIn("think", seen[0])
        self.assertNotIn("think", seen[1])
        self.assertNotIn("think", seen[2])
        V2._NO_THINK_MODELS.discard("non-think-model")

    def test_run_models_summary_and_resume(self):
        tmp = tempfile.mkdtemp(prefix="modeleval_")
        f = os.path.join(tmp, "S001.json")
        save(CONV, f)
        calls = []

        def fake_call(model, system, user, host, seed, schema=None, temperature=0):
            calls.append(model)
            st = "확정" if model == "good:8b" else "미결"
            return json.dumps({"items": [{"type": "decision", "summary": "예산", "status": st,
                                          "owner": None, "target_users": [], "evidence_ids": [1, 2], "confidence": 0.9}]},
                              ensure_ascii=False), 0.1, {}

        orig = M.L.call_ollama
        M.L.call_ollama = fake_call
        try:
            out = os.path.join(tmp, "out")
            rows, _ = M.run_models(["good:8b", "weak:4b"], [f], [1], 0.0, True, out, "files", unload=False, warmup=False)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["overall"]["status_acc"]["mean"], 1.0)
            self.assertEqual(rows[1]["overall"]["status_acc"]["mean"], 0.0)
            self.assertTrue(os.path.exists(os.path.join(out, "models.md")))
            # resume skips completed models
            prev_n = len(calls)
            M.run_models(["good:8b", "weak:4b"], [f], [1], 0.0, True, out, "files", resume=True, unload=False, warmup=False)
            self.assertEqual(len(calls), prev_n)
        finally:
            M.L.call_ollama = orig


if __name__ == "__main__":
    unittest.main()
