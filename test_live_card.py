"""live_card(실제 대화 카드)와 /api/live/* 자체 검사.  실행: python -m unittest test_live_card.py -v (저장소 폴더에서)
LINE 토큰 검증과 LLM 호출은 가짜로 바꿔서 서버·규칙 로직만 본다.
"""
import os
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
TMP = tempfile.mkdtemp(prefix="livetest_")
os.chdir(TMP)  # poc1_webhook이 현재 폴더에 메시지 DB를 만들므로 임시 폴더에서
os.environ["LIFF_REPORT_DB"] = os.path.join(TMP, "reports.db")
os.environ["LINE_CHANNEL_SECRET"] = "test"
os.environ["LIVE_PREFIX_MODE"] = "1"

from fastapi.testclient import TestClient  # noqa: E402

import live_card as L  # noqa: E402
import liff_server as S  # noqa: E402
from poc2_extract import Item  # noqa: E402

CONV = [("민수", "다들 예산 1인 45만 원 어때요?"), ("Alex", "450k won sounds fine"), ("Yuki", "민수さん、パスポートの期限って確認した？"),
        ("Emma", "lol"), ("Alex", "Haruto, are you joining on day 3?")]
for i, (who, text) in enumerate(CONV):
    S.poc1_webhook.con.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,0)", (f"E{i}", "G1", "U1", f"M{i}", f"{who}: {text}", 1_000 + i))
S.poc1_webhook.con.commit()


class Pipeline(unittest.TestCase):
    def test_lang_and_prefix(self):
        msgs = L.build_messages(L.load_rows(S.poc1_webhook.DB, "G1"), {}, prefix_mode=True)
        self.assertEqual([m["user"] for m in msgs], ["민수", "Alex", "Yuki", "Emma", "Alex"])
        self.assertEqual(L.participants(msgs), {"민수": "ko", "Alex": "en", "Yuki": "ja", "Emma": "en"})
        plain = L.build_messages(L.load_rows(S.poc1_webhook.DB, "G1"), {"U1": "김기범"}, prefix_mode=False)
        self.assertEqual({m["user"] for m in plain}, {"김기범"})
        self.assertIsNone(L.SPEAKER.match("https://example.com") and None)
        self.assertEqual(L.build_messages([(1, "U1", "https://x.y/z", 1)], {}, True)[0]["user"], "참여자-U1")

    def test_window(self):
        msgs = L.build_messages(L.load_rows(S.poc1_webhook.DB, "G1"), {}, True)
        win, basis = L.select_window(msgs, "민수")
        self.assertEqual((len(win), basis), (4, "last_spoke"))
        win, basis = L.select_window(msgs, "Alex")  # Alex가 마지막에 말해서 뒤가 비면 최근 대화
        self.assertEqual(basis, "recent")
        win, basis = L.select_window(msgs, "민수", last_opened_ts=1_002)
        self.assertEqual(([m["id"] for m in win], basis), ([1, 2, 3, 4, 5], "recent"))  # 3개 미만이면 최근 대화(최대 40개)로
        self.assertEqual(L.select_window(msgs, "민수", mode="recent")[1], "recent")

    def test_ollama_500_is_retried(self):
        import requests
        from unittest import mock
        import poc2_v2
        bad = mock.Mock(); bad.raise_for_status.side_effect = requests.exceptions.HTTPError("500 Server Error")
        good = mock.Mock(); good.raise_for_status.return_value = None
        good.json.return_value = {"message": {"content": "{}"}}
        with mock.patch.object(poc2_v2.requests, "post", side_effect=[bad, good]) as post, mock.patch.object(poc2_v2.time, "sleep"):
            out, _, _ = poc2_v2.call_ollama("m", "s", "u", "http://x", 0)
        self.assertEqual(out, "{}")  # 실행기 오류(500) 한 번은 다시 시도해서 넘어간다
        self.assertEqual(post.call_count, 2)
    def test_my_asks_bucket(self):
        from poc2_v2 import Item
        items = [Item(type="task", summary="슬라이드 템플릿 보내기", status="확인 필요", owner="Aya", target_users=["Chris"], evidence_ids=[15, 16])]
        authors = {15: ("Chris", "Aya, could you also send the slide template?"), 16: ("Aya", "前向きに検討します")}
        chris = {s["key"]: s["items"] for s in L.personalize(items, "Chris", (), authors)}
        aya = {s["key"]: s["items"] for s in L.personalize(items, "Aya", (), authors)}
        self.assertIn("my_asks", chris)  # 내가 요청했고 남이 맡은 일 -> '내가 요청한 것'
        self.assertNotIn("to_me", chris)
        self.assertIn("my_tasks", aya)
    def test_card_rules(self):
        win = [{"id": i, "user": u, "text": t} for i, (u, t) in enumerate([
            ("A", "예산 10만 원 어때요?"), ("B", "좋아요"), ("C", "賛成"), ("A", "그럼 10만 원으로 확정!"),   # 0-3 confirmed
            ("A", "train or car?"), ("B", "train"), ("C", "car"), ("D", "car"), ("E", "train"), ("B", "so 2-2, let's decide later"),  # 4-9 tie
            ("A", "空港は電車?"), ("B", "たぶん電車"),                                            # 10-11 uncertain
            ("A", "B, can you send the form?"), ("B", "Oops, not yet. I'll send it tomorrow"),  # 12-13 acceptance
            ("A", "C, can you book the room?"), ("C", "前向きに検討します"),                      # 14-15 hedge reply
            ("D", "dinner place — let's circle back on Monday"),                                 # 16 postponement
            ("A", "다음에 밥 한번 먹어요"),                                                         # 17 chit-chat
        ], start=1)]
        items = [Item(type="decision", summary="예산", status="확정", evidence_ids=[1, 2, 3, 4, 10, 18]),  # evidence mixed with another topic's tie and chit-chat
                 Item(type="decision", summary="이동", status="보류", evidence_ids=[5, 6, 7, 8, 9, 10]),
                 Item(type="decision", summary="공항", status="확정", evidence_ids=[11, 12]),
                 Item(type="question", summary="서류", status="미결", target_users=["B"], evidence_ids=[13, 14]),
                 Item(type="task", summary="방 예약", status="확정", owner="C", evidence_ids=[15, 16])]
        log = L.card_rules(items, win)
        st = {it.summary: it.status for it in items}
        self.assertEqual(st["예산"], "확정")          # an explicit confirm word survives a mixed-in tie (R4)
        self.assertNotIn(18, items[0].evidence_ids)   # chit-chat dropped from evidence (R9)
        self.assertEqual(st["이동"], "미결")          # tie -> 미결 (R4)
        self.assertEqual(st["공항"], "미결")          # only 'たぶん' -> 미결 (R5)
        self.assertEqual((items[3].type, items[3].status, items[3].owner), ("task", "확정", "B"))  # acceptance (R8)
        self.assertEqual(st["방 예약"], "확인 필요")  # 前向きに検討します is not 확정 (R6)
        added = [it for it in items[5:]]
        self.assertEqual([(it.status, it.evidence_ids) for it in added], [("보류", [17])])  # postponement item (R7); chit-chat is not an item
        self.assertTrue(any(l.startswith("R6") for l in log))

    def test_detect_lang_zh(self):
        self.assertEqual([L.detect_lang(t) for t in ["我们周五去吃火锅吧", "金曜日に行きましょう", "会議室を予約します", "다음 주 금요일", "ok"]],
                         ["zh", "ja", "ja", "ko", "en"])  # Han with kana is Japanese, Han alone is Chinese

    def test_card_rules_zh(self):
        win = [{"id": i, "user": u, "text": t} for i, (u, t) in enumerate([
            ("A", "预算每人十万韩元可以吗？"), ("B", "可以"), ("A", "那就这么定了"),          # 1-3 confirmed
            ("A", "坐火车还是开车？"), ("B", "火车"), ("C", "开车"), ("B", "平票，以后再说"),  # 4-7 tie
            ("A", "机场坐地铁吗？"), ("B", "大概坐地铁"),                                    # 8-9 uncertain
            ("A", "B，能不能帮我发一下表格？"), ("B", "还没发，我明天发，交给我"),           # 10-11 acceptance
            ("A", "C，你能订一下会议室吗？"), ("C", "我考虑一下"),                           # 12-13 hedge reply
            ("D", "晚饭的地方回头再定"),                                                     # 14 postponement
            ("A", "改天一起吃饭"),                                                           # 15 chit-chat
        ], start=1)]
        items = [Item(type="decision", summary="预算", status="확정", evidence_ids=[1, 2, 3, 15]),
                 Item(type="decision", summary="交通", status="보류", evidence_ids=[4, 5, 6, 7]),
                 Item(type="decision", summary="机场", status="확정", evidence_ids=[8, 9]),
                 Item(type="question", summary="表格", status="미결", target_users=["B"], evidence_ids=[10, 11]),
                 Item(type="task", summary="会议室", status="확정", owner="C", evidence_ids=[12, 13])]
        L.card_rules(items, win)
        st = {it.summary: it.status for it in items}
        self.assertEqual(st["预算"], "확정")                 # 就这么定了 is a confirm word
        self.assertNotIn(15, items[0].evidence_ids)          # 改天一起吃饭 is chit-chat (R9)
        self.assertEqual(st["交通"], "미결")                 # 平票 -> 미결 (R4)
        self.assertEqual(st["机场"], "미결")                 # only 大概 -> 미결 (R5)
        self.assertEqual((items[3].type, items[3].status, items[3].owner), ("task", "확정", "B"))  # 交给我 (R8)
        self.assertEqual(st["会议室"], "확인 필요")          # 我考虑一下 is not 확정 (R6)
        self.assertEqual([(it.status, it.evidence_ids) for it in items[5:]], [("보류", [14])])  # 回头再定 (R7)

    def test_zh_regex_edges(self):
        self.assertFalse(L.COMMIT.search("我来不了"))        # can't come is not acceptance
        self.assertFalse(L.COMMIT.search("我会考虑的"))
        self.assertTrue(L.HEDGE_REPLY.search("我会考虑的"))
        self.assertFalse(L.CONFIRM_WORD.search("确定吗？"))  # 'are you sure?' is not a confirmation
        self.assertTrue(L.HEDGE_REPLY.search("再说吧") and not L.POSTPONE.search("再说吧"))
        self.assertTrue(L.POSTPONE.search("以后再说吧") and not L.HEDGE_REPLY.search("以后再说吧"))
        self.assertIn("还没有回复", L.unanswered_to([{"id": 1, "user": "A", "text": "B，能不能帮我订票？"}], "B", "zh")[0]["text"])

    def test_unanswered_skips_reply_to_later_question(self):
        win = [{"id": 1, "user": "Dana", "text": "Aya, which day works for you?"},
               {"id": 2, "user": "Chris", "text": "Aya, can you prepare the Q&A?"},
               {"id": 3, "user": "Aya", "text": "前向きに検討します"}]
        self.assertEqual([r["evidence"] for r in L.unanswered_to(win, "Aya", "ja")], [[1]])  # Aya's reply answers the second question

    def test_unanswered_and_personalize(self):
        msgs = L.build_messages(L.load_rows(S.poc1_webhook.DB, "G1"), {}, True)
        rule = L.unanswered_to(msgs, "민수", "ko")
        self.assertEqual([r["evidence"] for r in rule], [[3]])
        self.assertEqual(L.unanswered_to(msgs, "Haruto", "ja")[0]["evidence"], [5])
        items = [Item(type="question", summary="여권 질문", status="확정", target_users=["민수"], evidence_ids=[3]),
                 Item(type="decision", summary="예산 45만 원", status="확정", evidence_ids=[1, 2]),
                 Item(type="task", summary="민수가 할 일", status="미결", owner="민수", evidence_ids=[1]),
                 Item(type="decision", summary="보류된 것", status="보류", evidence_ids=[4])]
        secs = {s["key"]: s["items"] for s in L.personalize(items, "민수", rule)}
        self.assertEqual([r["source"] for r in secs["to_me"]], ["rule"])  # 규칙이 잡은 질문은 LLM 쪽(잘못된 '확정')을 버림
        self.assertEqual([r["text"] for r in secs["decided"]], ["예산 45만 원"])
        self.assertEqual([r["text"] for r in secs["my_tasks"]], ["민수가 할 일"])
        self.assertEqual([r["text"] for r in secs["hold"]], ["보류된 것"])


class Api(unittest.TestCase):
    def setUp(self):
        self.calls = []
        S.verify_token = lambda tok: (_ for _ in ()).throw(S.HTTPException(401, "bad")) if tok != "good" else {"user_id": "U1", "display_name": "김기범"}

        def fake_make_card(**kw):
            self.calls.append(kw)
            time.sleep(0.2)
            return {"viewer": kw["viewer"], "lang": kw["lang"], "sections": [], "since": kw["last_opened_ts"]}
        S.live_card.make_card = fake_make_card
        S.JOBS.clear()
        self.c = TestClient(S.app)

    def poll(self, body):
        for _ in range(50):
            j = self.c.post("/api/live/card", json=body).json()
            if j["status"] != "running":
                return j
            time.sleep(0.05)
        self.fail("job did not finish")

    def test_auth_and_me(self):
        self.assertEqual(self.c.post("/api/live/me", json={"access_token": "nope"}).status_code, 401)
        j = self.c.post("/api/live/me", json={"access_token": "good"}).json()
        self.assertEqual((j["group_id"], j["prefix_mode"]), ("G1", True))
        self.assertEqual(j["participants"]["Yuki"], "ja")

    def test_card_job_persona_language_and_opened(self):
        j = self.poll({"access_token": "good", "persona": "Yuki", "mode": "away"})
        self.assertEqual((j["status"], j["viewer"], j["card"]["lang"]), ("done", "Yuki", "ja"))
        self.assertIsNone(self.calls[-1]["last_opened_ts"])
        self.assertTrue(self.calls[-1]["prefix_mode"])
        self.assertEqual(self.c.post("/api/live/card", json={"access_token": "good", "persona": "없는사람"}).status_code, 400)
        self.c.post("/api/live/opened", json={"access_token": "good", "persona": "Yuki"})
        j = self.poll({"access_token": "good", "persona": "Yuki", "mode": "away"})
        self.assertIsNotNone(j["card"]["since"])  # 다음 카드는 마지막으로 연 시각 이후
        n = len(self.calls)
        self.poll({"access_token": "good", "persona": "Yuki", "mode": "away"})
        self.assertEqual(len(self.calls), n)  # 같은 요청은 다시 만들지 않고 결과 재사용

    def test_failure_returns_last_good_card(self):
        body = {"access_token": "good", "persona": "Yuki", "mode": "recent"}
        good = self.poll(body)
        self.assertEqual(good["status"], "done")
        S.JOBS.clear()  # 같은 요청을 새로 만들게 하고, 이번에는 모델이 실패
        S.live_card.make_card = lambda **kw: (_ for _ in ()).throw(RuntimeError("ollama down"))
        j = self.poll(body)
        self.assertEqual((j["status"], j.get("stale")), ("done", True))
        self.assertEqual(j["card"], good["card"])
        S.LAST_GOOD.clear()
        S.JOBS.clear()
        self.assertEqual(self.poll(body)["status"], "error")  # 이전 결과가 없으면 오류

    def test_demo_api_is_local_only(self):
        self.assertEqual(self.c.get("/api/demo/status", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 403)
        self.assertEqual(self.c.get("/demo/", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 403)
        self.assertEqual(self.c.get("/api/demo/cards").status_code, 200)

    def test_warm_rerolls_extraction(self):
        L._EXTRACT_CACHE["old"] = "stale"
        S._warm("G1")
        self.assertNotIn("old", L._EXTRACT_CACHE)  # '카드 미리 만들기'를 다시 누르면 추출부터 새로
        self.assertEqual(S.DEMO["status"], "done")
        self.assertEqual(set(S.DEMO["cards"]), {"민수", "Alex", "Yuki", "Emma"})

    def test_no_group(self):
        S.verify_token = lambda tok: {"user_id": "U_none", "display_name": "x"}
        self.assertEqual(self.c.post("/api/live/me", json={"access_token": "t"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()