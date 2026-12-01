"""run_ablation_eval.py 자체 검사 (가짜 LLM).  실행: python -m unittest eval_tools/test_ablation_eval.py -v"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from common import save  # noqa: E402
from poc2_extract import Item  # noqa: E402
import run_ablation_eval as A  # noqa: E402


class T(unittest.TestCase):
    def test_r11_r12_r13_r14_behavior(self):
        win = [
            {"id": 1, "user": "민수", "text": "Alex, can you present slide 3?"},
            {"id": 2, "user": "Alex", "text": "I'll try to if I can make it"},         # R11 conditional
            {"id": 3, "user": "Yuki", "text": "민수, 토요일 모임 올 수 있어?"},
            {"id": 4, "user": "민수", "text": "토요일은 어려울 것 같아요"},             # R12 refusal
            {"id": 5, "user": "Wei", "text": "大家周五去吃火锅吧"},
            {"id": 6, "user": "Mei", "text": "哪家店？", "reply_to": 5},                # R13 reply_to -> Wei
            {"id": 7, "user": "Alex", "text": "Yuki, please book the seminar room?"},  # R14 1-speaker ask task
        ]
        items = [
            Item(type="task", summary="슬라이드 발표", status="확정", owner="Alex", target_users=[], evidence_ids=[1, 2]),
            Item(type="decision", summary="토요일 모임", status="확정", owner=None, target_users=[], evidence_ids=[3, 4]),
            Item(type="question", summary="식당 위치", status="미결", owner=None, target_users=[], evidence_ids=[6]),
            Item(type="task", summary="세미나실 예약", status="확정", owner="Yuki", target_users=[], evidence_ids=[7]),
        ]
        A.apply_extra_rules(items, win, enable_r11=True, enable_r12=True, enable_r13=True, enable_r14=True)
        self.assertEqual(items[0].status, "미결")
        self.assertEqual(items[1].status, "미결")
        self.assertEqual(items[2].target_users, ["Wei"])
        self.assertEqual(items[3].status, "미결")

    def test_critic_only_checks_unconfirmed_word_items(self):
        win = [
            {"id": 1, "user": "A", "text": "목요일 확정합시다!"},
            {"id": 2, "user": "B", "text": "네 확정!"},
            {"id": 3, "user": "A", "text": "B, can you edit the doc?"},
            {"id": 4, "user": "B", "text": "Let me get back to you after checking"},
        ]
        items = [
            Item(type="decision", summary="목요일 일정", status="확정", evidence_ids=[1, 2]),
            Item(type="task", summary="문서 편집", status="확정", owner="B", evidence_ids=[3, 4]),
        ]
        seen = []

        def fake_critic(sys_p, usr_p, seed):
            seen.append(json.loads(usr_p))
            return json.dumps({"verdicts": [{"idx": 1, "confirmed": False, "suggested_status": "확인 필요"}]}), 0.1, {}

        out, _, log = A.critic_verify_confirmed(items, win, caller=fake_critic)
        self.assertEqual(len(seen[0]["items_to_verify"]), 1)  # item 0 has CONFIRM_WORD so skipped
        self.assertEqual(out[0].status, "확정")
        self.assertEqual(out[1].status, "확인 필요")
        self.assertEqual(len(log), 1)

    def test_adaptive_topic_fallback_on_collapse(self):
        conv = {
            "scenario_id": "S999", "creator": "한형빈", "participants": {"A": "ko", "B": "en"},
            "messages": [{"id": 1, "user": "A", "text": "예산 10만 원 어때요?"}, {"id": 2, "user": "B", "text": "Agreed!"}],
            "gold_items": [{"gid": "I1", "type": "decision", "status": "확정", "anchor_ids": [1, 2], "note": "예산"}],
            "must_not_be_confirmed_ids": [],
        }
        ext_calls = []

        def fake_seg(c, s):
            return [{"label": "전체", "message_ids": [1, 2]}], {"seconds": 0.1}

        def fake_ext(c, s):
            ext_calls.append(len(c["messages"]))
            return json.dumps({"items": [{"type": "decision", "summary": "예산", "status": "확정",
                                          "owner": None, "target_users": [], "evidence_ids": [1, 2], "confidence": 0.9}]})

        its, _, info = A.extract_adaptive_topic(conv, 1, 0.0, seg_fn=fake_seg, ext_fn=fake_ext)
        self.assertTrue(info["collapsed"])
        self.assertEqual(ext_calls, [2])
        self.assertEqual(len(its), 1)

    def test_rules_ablation_runner(self):
        tmp = tempfile.mkdtemp(prefix="abl_")
        conv = {
            "scenario_id": "S001", "creator": "한형빈", "participants": {"A": "ko", "B": "en"},
            "messages": [{"id": 1, "user": "A", "text": "B, can you send it?"}, {"id": 2, "user": "B", "text": "I'll try to if I can"}],
            "gold_items": [{"gid": "I1", "type": "task", "status": "미결", "anchor_ids": [1, 2], "target": "B", "note": "전송"}],
            "must_not_be_confirmed_ids": [],
        }
        f = os.path.join(tmp, "S001.json")
        save(conv, f)
        raw = json.dumps({"items": [{"type": "task", "summary": "전송", "status": "확정",
                                     "owner": "B", "target_users": [], "evidence_ids": [1, 2], "confidence": 0.7}]})
        rows, _ = A.run_rules_ablation([f], [1], 0.0, os.path.join(tmp, "out"), "files", llm_call=lambda s, u, sd, t: (raw, 0.1, {}))
        by = {r["condition"]: r["overall"] for r in rows}
        self.assertEqual(by["r1_r3"]["critical_mislabel"]["mean"], 1)
        self.assertEqual(by["current"]["critical_mislabel"]["mean"], 0)
        self.assertEqual(by["plus_r11"]["critical_mislabel"]["mean"], 0)
        self.assertEqual(by["plus_r11"]["status_acc"]["mean"], 1.0)


if __name__ == "__main__":
    unittest.main()
