"""run_eval.py 자체 검사 (LLM 호출은 가짜).  실행: python -m unittest eval_tools/test_run_eval.py -v (저장소 폴더에서)"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import run_eval as R  # noqa: E402
from common import save  # noqa: E402

CONV = {
    "scenario_id": "S900", "creator": "김기범", "description": "테스트",
    "participants": {"민수": "ko", "Yuki": "ja", "Alex": "en"},
    "messages": [
        {"id": 1, "user": "민수", "text": "예산 45만 원 어때요?"},
        {"id": 2, "user": "Alex", "text": "450k is fine"},
        {"id": 3, "user": "Yuki", "text": "賛成です"},
        {"id": 4, "user": "Alex", "text": "Yuki, can you book the hotel?"},
        {"id": 5, "user": "민수", "text": "렌터카는요?"},
        {"id": 6, "user": "Alex", "text": "ok"},
        {"id": 7, "user": "민수", "text": "ㅋㅋ"},
        {"id": 8, "user": "Alex", "text": "レンタカーは検討します"},
    ],
    "gold_items": [
        {"gid": "I1", "type": "decision", "status": "확정", "anchor_ids": [1, 2, 3], "note": "예산"},
        {"gid": "I2", "type": "question", "status": "미결", "anchor_ids": [4], "target": "Yuki", "note": "호텔 예약 요청"},
        {"gid": "I3", "type": "decision", "status": "확인 필요", "anchor_ids": [5, 8], "note": "렌터카"},
    ],
    "must_not_be_confirmed_ids": [8],
}


def fake_llm(items):
    def call(model, system, user, host, seed, schema=None, temperature=0):
        return json.dumps({"items": items}, ensure_ascii=False), 0.1, {}
    return call


def seeded_llm(by_seed, calls=None):
    def call(model, system, user, host, seed, schema=None, temperature=0):
        if calls is not None:
            calls.append((seed, temperature))
        return json.dumps({"items": by_seed[seed]}, ensure_ascii=False), 0.1, {}
    return call


LLM_ITEMS = [
    {"type": "decision", "summary": "예산", "status": "확정", "owner": None, "target_users": [], "evidence_ids": [1, 2, 3], "confidence": 0.9},
    {"type": "task", "summary": "호텔 예약", "status": "미결", "owner": "Yuki", "target_users": [], "evidence_ids": [4], "confidence": 0.8},
    {"type": "decision", "summary": "렌터카", "status": "확정", "owner": None, "target_users": [], "evidence_ids": [5, 8], "confidence": 0.5},
]


class T(unittest.TestCase):
    def setUp(self):
        self.orig = R.L.call_ollama
        R.L.call_ollama = fake_llm(LLM_ITEMS)
        self.tmp = tempfile.mkdtemp(prefix="evaltest_")

    def tearDown(self):
        R.L.call_ollama = self.orig

    def test_rule_replaces_llm_item(self):
        res = R.run_pipeline(CONV, use_rule=True)
        self.assertEqual([it["evidence_ids"] for it in res["rule_items"]], [[4]])
        self.assertEqual(res["rule_items"][0]["target_users"], ["Yuki"])
        self.assertEqual(len(res["dropped_by_rule"]), 1)  # LLM의 '호텔 예약' task 가 규칙 question 으로 바뀜
        m = R.evaluate(res["final_items"], CONV)
        self.assertEqual(m["rows"][1]["pred_type"], "question")

    def test_no_rule(self):
        res = R.run_pipeline(CONV, use_rule=False)
        self.assertEqual(res["rule_items"], [])
        self.assertEqual(len(res["final_items"]), 3)

    def test_metrics_and_outputs(self):
        out = os.path.join(self.tmp, "run")
        summary, _ = R.run([self._gold_file()], [1, 2], 0.0, True, out, "files")
        o = summary["overall"]
        self.assertEqual(o["recall"]["mean"], 1.0)
        # LLM marks the rental car (gold 확인 필요) as 확정; R2 cannot catch it (two speakers), but R6 lowers it via the hedge reply in evidence
        self.assertAlmostEqual(o["status_acc"]["mean"], 1.0, places=3)
        self.assertEqual(o["critical_mislabel"]["mean"], 0)
        self.assertEqual(o["hedge_confirmed"]["mean"], 0)
        self.assertEqual(o["status_acc"]["sd"], 0.0)
        self.assertEqual(summary["status_confusion"]["확인 필요"]["확인 필요"], 2)  # summed over 2 seeds
        for f in ("S900_s1.json", "S900_s2.json", "summary.json", "summary.md"):
            self.assertTrue(os.path.exists(os.path.join(out, f)), f)
        self.assertIn("김기범", summary["per_creator"])

    def test_failure_does_not_stop_run(self):
        def boom(conv, **kw):
            raise RuntimeError("ollama down")
        with self.assertRaises(SystemExit):
            R.run([self._gold_file()], [0], 0.0, True, os.path.join(self.tmp, "x"), "files", pipeline=boom)
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "x", "S900_s0.json")))

    def test_select_files_guards_test_set(self):
        root = os.path.join(self.tmp, "eval_data")
        save(CONV, os.path.join(root, "gold", "S900.json"))
        files, src = R.select_files(root=root)  # split.json 없음 -> 모든 gold
        self.assertEqual(src, "all-gold")
        self.assertEqual(len(files), 1)
        with self.assertRaises(SystemExit):  # split.json 없이는 평가용을 못 연다
            R.select_files(final=True, root=root, confirm=lambda _: R.FINAL_PHRASE)
        save({"dev": ["S900"], "test": ["S901"], "test_sha": {}}, os.path.join(root, "split.json"))
        files, src = R.select_files(root=root)
        self.assertEqual((src, [os.path.basename(f) for f in files]), ("dev", ["S900.json"]))
        with self.assertRaises(SystemExit):  # 확인 문구가 틀리면 취소
            R.select_files(final=True, root=root, confirm=lambda _: "yes")

    def test_vote_majority_and_conservative_tie(self):
        def item(ev, status, summary="x"):
            return {"type": "decision", "summary": summary, "status": status, "owner": None, "target_users": [],
                    "evidence_ids": ev, "confidence": 0.5}
        by_seed = {  # 렌터카: 2:1로 '확인 필요' / 예산: 세 seed가 모두 달라 동률 -> 가장 보수적인 '미결' / [7]은 1표뿐이라 버림
            1: [item([1, 2, 3], "확정"), item([5, 8], "확인 필요")],
            2: [item([1, 2, 3], "보류"), item([5, 8], "확인 필요")],
            3: [item([1, 2, 3], "미결"), item([5, 8], "확정"), item([7], "확정")],
        }
        R.L.call_ollama = seeded_llm(by_seed)
        res = R.run_vote(CONV, seeds=[1, 2, 3], use_rule=False)
        got = {tuple(it.evidence_ids): it.status for it in res["final_items"]}
        self.assertEqual(got, {(1, 2, 3): "미결", (5, 8): "확인 필요"})
        self.assertEqual(sorted(res["per_seed_llm_items"]), ["1", "2", "3"])
        with self.assertRaises(SystemExit):  # 3의 배수가 아니면 거부
            R.run([self._gold_file()], [1, 2], 0.7, True, os.path.join(self.tmp, "v"), "files", vote=True)

    def test_vote_run_outputs(self):
        out = os.path.join(self.tmp, "vote")
        summary, meta = R.run([self._gold_file()], [1, 2, 3, 4, 5, 6], 0.7, True, out, "files", vote=True)
        self.assertEqual(summary["seeds"], ["1-2-3", "4-5-6"])
        self.assertTrue(meta["vote"])
        for f in ("S900_s1-2-3.json", "S900_s4-5-6.json", "summary.md"):
            self.assertTrue(os.path.exists(os.path.join(out, f)), f)

    def test_compare_calls_llm_once_per_seed(self):
        calls = []
        R.L.call_ollama = seeded_llm({s: LLM_ITEMS for s in (1, 2, 3)}, calls)
        out = os.path.join(self.tmp, "cmp")
        rows, meta = R.compare([self._gold_file()], [1, 2, 3], [0.0, 0.7], out, "files")
        self.assertEqual(len(calls), 6)  # seed 3개 × temperature 2개, 조건 8개는 같은 출력을 나눠 씀
        self.assertEqual(len(rows), 8)
        by = {r["condition"]: r["overall"] for r in rows}
        # 같은 LLM 출력에서 규칙만 바뀜: 규칙 켬이면 호텔 예약이 question 으로 바뀌어 type 정확도가 오른다
        self.assertGreater(by["t0.7_single_rule"]["type_acc"]["mean"], by["t0.7_single_norule"]["type_acc"]["mean"])
        self.assertTrue(os.path.exists(os.path.join(out, "compare.md")))
        self.assertTrue(os.path.exists(os.path.join(out, "t0.0_vote_rule", "summary.md")))

    def _gold_file(self):
        f = os.path.join(self.tmp, "S900.json")
        save(CONV, f)
        return f


if __name__ == "__main__":
    unittest.main()
