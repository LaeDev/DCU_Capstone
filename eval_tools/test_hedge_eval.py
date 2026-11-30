"""run_hedge_eval.py 자체 검사 (가짜 LLM).  실행: python -m unittest eval_tools/test_hedge_eval.py -v"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import run_hedge_eval as H  # noqa: E402


class HedgeEvalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hedgetest_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_builtin_cases_structure(self):
        cases = H.builtin_cases()
        self.assertEqual(len(cases), 28)
        langs = {c["hedge_lang"] for c in cases}
        self.assertEqual(langs, {"ko", "ja", "en", "zh"})
        hedges = [c for c in cases if not c["is_control"]]
        ctls = [c for c in cases if c["is_control"]]
        self.assertEqual((len(hedges), len(ctls)), (24, 4))
        # 각 언어에 정규식 밖 완곡 표현 1개 이상 포함
        out_of_regex = [c for c in hedges if not c["regex_covered"]]
        self.assertEqual(len(out_of_regex), 4)

    def test_paired_ablation_and_report(self):
        # 첫 번째 완곡 케이스(H_ja_ev1)와 대조군(H_ko_ctl)으로 짝지은 비교 검증
        cases = [c for c in H.builtin_cases() if c["scenario_id"] in ("H_ja_ev1", "H_ko_ctl")]

        def fake_call(conv, seed, temp):
            ids = [m["id"] for m in conv["messages"]]
            # 가짜 LLM은 일부러 두 케이스 모두 '확정'으로 오분류한다 -> full_rules는 H_ja_ev1만 강등하고 H_ko_ctl은 유지해야 함
            item = {"type": "decision", "summary": "항목", "status": "확정", "owner": None,
                    "target_users": [], "evidence_ids": ids[:3], "confidence": 0.9}
            return json.dumps({"items": [item]}, ensure_ascii=False), 0.1, {}

        out = os.path.join(self.tmp, "hedge_run")
        summary, _ = H.run_experiment(cases, [1], 0.0, out, "test", llm_call=fake_call)
        self.assertEqual(summary["raw_llm"]["hedges_confirmed"], 1)
        self.assertEqual(summary["raw_llm"]["flip_rate"], 1.0)
        self.assertEqual(summary["full_rules"]["hedges_confirmed"], 0)
        self.assertEqual(summary["full_rules"]["flip_rate"], 0.0)
        self.assertEqual(summary["full_rules"]["controls_preserved"], 1)
        self.assertEqual(summary["full_rules"]["control_preserve_rate"], 1.0)
        self.assertTrue(os.path.exists(os.path.join(out, "summary.md")))
        self.assertTrue(os.path.exists(os.path.join(out, "summary.json")))


if __name__ == "__main__":
    unittest.main()
