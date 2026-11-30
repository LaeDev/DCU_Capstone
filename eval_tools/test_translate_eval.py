"""run_translate_eval.py 자체 검사 (가짜 LLM).  실행: python -m unittest eval_tools/test_translate_eval.py -v"""
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import run_translate_eval as T  # noqa: E402

CONV = {
    "scenario_id": "T900",
    "participants": {"민수": "ko", "Yuki": "ja", "Alex": "en"},
    "messages": [
        {"id": 1, "user": "민수", "text": "예산 45만 원 어때요?"},
        {"id": 2, "user": "Alex", "text": "450k won is fine"},
        {"id": 3, "user": "Yuki", "text": "私も45万ウォンで確定です"},
        {"id": 4, "user": "Alex", "text": "Yuki, can you send the slide template?"},
        {"id": 5, "user": "Yuki", "text": "前向きに検討します"},
    ],
    "gold_items": [
        {"gid": "G1", "type": "decision", "status": "확정", "anchor_ids": [1, 2, 3], "note": "예산 45만 원"},
        {"gid": "G2", "type": "task", "status": "확인 필요", "anchor_ids": [4, 5], "target": "Yuki", "note": "템플릿"},
    ],
    "must_not_be_confirmed_ids": [5],
}


class TranslateEvalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="trtest_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_compare_modes_and_quality_checks(self):
        def fake_llm(system, user, seed, temp):
            # 번역된 영어 문장이 들어온 Mode A에서는 흐리는 말이 '확정'으로 뒤집히는 상황을 흉내 냄
            is_translated_en = "positively consider" in user
            st2 = "확정" if is_translated_en else "확인 필요"
            sum1 = "45万ウォンで確定" if "반드시 일본어" in system else "Budget 450k won" if "반드시 영어" in system else "예산 45만 원 확정"
            sum2 = "テンプレート確認" if "반드시 일본어" in system else "Slide template request" if "반드시 영어" in system else "템플릿 전송"
            items = [
                {"type": "decision", "summary": sum1, "status": "확정", "owner": None, "target_users": [], "evidence_ids": [1, 2, 3], "confidence": 0.9},
                {"type": "task", "summary": sum2, "status": st2, "owner": "Yuki", "target_users": [], "evidence_ids": [4, 5], "confidence": 0.8},
            ]
            return json.dumps({"items": items}, ensure_ascii=False), 0.1, {}

        def fake_chat(kind, body, lang):
            texts = json.loads(body["messages"][1]["content"])
            if kind == "translate_msgs":
                if lang == "en":
                    return ["450k won?", "450k won is fine", "confirmed 450k", "Yuki, send template?", "I will positively consider it"]
                return ["予算45万ウォン？", "45万ウォン大丈夫", "45万ウォン確定", "テンプレート送れますか？", "前向きに検討します"]
            # B0 단순 번역: 일부러 일본어에서 円 오역·영어에서 과거형(sent) 오역 재현
            if lang == "ja":
                return ["予算45万円確定", "テンプレート送信済み"][:len(texts)]
            return ["Budget 450k won decided", "Template sent"][:len(texts)]

        def fake_tr(texts, lang, names, ctx, statuses):
            if lang == "ja":
                return ["予算45万ウォン確定", "テンプレート送信依頼"][:len(texts)], 0.1
            return ["Budget 450k won confirmed", "Slide template request"][:len(texts)], 0.1

        out = os.path.join(self.tmp, "tr_run")
        summary, _ = T.run_comparison([CONV], ["ja", "en"], [1], 0.0, out, llm_call=fake_llm, chat_fn=fake_chat, tr_fn=fake_tr)
        # B(CORE)는 상태 뒤집힘 0, 통화 보존 1.0, 비확정 완료형 없음 1.0
        self.assertEqual(summary["overall"]["B_ext_then_tr"]["status_flip_rate"], 0.0)
        self.assertEqual(summary["overall"]["B_ext_then_tr"]["currency_ok_rate"], 1.0)
        self.assertEqual(summary["overall"]["B_ext_then_tr"]["no_past_flip_rate"], 1.0)
        # B0(단순 번역)는 일본어 万円 오역과 비확정 완료형(sent/済み)을 탐지한다
        self.assertEqual(summary["by_lang"]["B0_plain_tr"]["ja"]["currency_ok_rate"], 0.0)
        self.assertEqual(summary["by_lang"]["B0_plain_tr"]["en"]["no_past_flip_rate"], 0.0)
        # A(번역->추출) 영어에서는 원문 흐리는 표현이 'positively consider'로 바뀌어 확정 오표시 발생
        self.assertEqual(summary["by_lang"]["A_tr_then_ext"]["en"]["hedge_confirmed"], 1)
        self.assertTrue(os.path.exists(os.path.join(out, "summary.md")))
        self.assertTrue(os.path.exists(os.path.join(out, "summary.json")))
        # 스키마 오류 시에도 전체 실험이 멈추지 않고 schema_errors로 기록된다
        def broken_llm(system, user, seed, temp):
            if "반드시 영어" in system and "positively consider" not in user:
                return '{"items": [{"type": "', 0.1, {}
            return fake_llm(system, user, seed, temp)
        out2 = os.path.join(self.tmp, "tr_err")
        s2, _ = T.run_comparison([CONV], ["en"], [1], 0.0, out2, llm_call=broken_llm, chat_fn=fake_chat, tr_fn=fake_tr)
        self.assertEqual(s2["overall"]["C_direct_lang"]["schema_errors"], 1)
        self.assertEqual(s2["overall"]["B_ext_then_tr"]["schema_errors"], 0)
        # 일본어 부정형('決定されませんでした')은 완료형 오역으로 오탐하지 않는다
        self.assertFalse(T.PAST_SETTLED["ja"].search("移動手段は同率で決定されませんでした。"))
        self.assertTrue(T.PAST_SETTLED["ja"].search("移動手段は電車に決定されました。"))


if __name__ == "__main__":
    unittest.main()
