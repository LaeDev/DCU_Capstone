"""core.live_card, core.rules 및 /api/live/* 자체 검사.

LINE 토큰 검증과 LLM 호출은 가짜로 교체해 서버와 규칙 로직만 검증한다.
실행: python -X utf8 -m unittest tests/test_live_card.py -v
"""
import os
import shutil
import tempfile
import time
import unittest
from unittest import mock

import requests
from fastapi.testclient import TestClient

from core import extractor as E
from core import live_card as L
from core import rules as R
from core import server as S
from core import webhook as W
from core.extractor import Item

CONV = [
    ("민수", "다들 예산 1인 45만 원 어때요?"),
    ("Alex", "450k won sounds fine"),
    ("Yuki", "민수さん、パスポートの期限って確認した？"),
    ("Emma", "lol"),
    ("Alex", "Haruto, are you joining on day 3?"),
]


def _seed_default_group() -> None:
    store = W.get_store()
    for i, (who, text) in enumerate(CONV):
        store.insert_message(f"E{i}", "G1", "U1", f"M{i}", f"{who}: {text}", 1_000 + i, False, None)


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="livetest_")
        self._orig_prefix = os.environ.get("LIVE_PREFIX_MODE")
        os.environ["LIVE_PREFIX_MODE"] = "1"
        W.configure_store(os.path.join(self.tmp, "messages.db"))
        S.configure_report_store(os.path.join(self.tmp, "reports.db"))
        _seed_default_group()

    def tearDown(self):
        W.configure_store(None)
        S.configure_report_store(None)
        L.clear_caches()
        if self._orig_prefix is None:
            os.environ.pop("LIVE_PREFIX_MODE", None)
        else:
            os.environ["LIVE_PREFIX_MODE"] = self._orig_prefix
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lang_and_prefix(self):
        msgs = L.build_messages(L.load_rows(W.get_store(), "G1"), {}, prefix_mode=True)
        self.assertEqual([m["user"] for m in msgs], ["민수", "Alex", "Yuki", "Emma", "Alex"])
        self.assertEqual(L.participants(msgs), {"민수": "ko", "Alex": "en", "Yuki": "ja", "Emma": "en"})
        plain = L.build_messages(L.load_rows(W.get_store(), "G1"), {"U1": "김기범"}, prefix_mode=False)
        self.assertEqual({m["user"] for m in plain}, {"김기범"})
        self.assertEqual(L.build_messages([(1, "U1", "https://x.y/z", 1)], {}, True)[0]["user"], "참여자-U1")

    def test_window(self):
        msgs = L.build_messages(L.load_rows(W.get_store(), "G1"), {}, True)
        win, basis = L.select_window(msgs, "민수")
        self.assertEqual((len(win), basis), (4, "last_spoke"))
        win, basis = L.select_window(msgs, "Alex")  # Alex가 마지막에 말해서 뒤가 비면 최근 대화
        self.assertEqual(basis, "recent")
        win, basis = L.select_window(msgs, "민수", last_opened_ts=1_002)
        self.assertEqual(([m["id"] for m in win], basis), ([1, 2, 3, 4, 5], "recent"))  # 3개 미만이면 최근 대화
        self.assertEqual(L.select_window(msgs, "민수", mode="recent")[1], "recent")

    def test_ollama_500_is_retried(self):
        bad = mock.Mock()
        bad.status_code = 500
        bad.raise_for_status.side_effect = requests.exceptions.HTTPError("500 Server Error")
        good = mock.Mock()
        good.status_code = 200
        good.raise_for_status.return_value = None
        good.json.return_value = {"message": {"content": "{}"}}
        with mock.patch.object(E.requests, "post", side_effect=[bad, good]) as post, mock.patch.object(E.time, "sleep"):
            out, _, _ = E.call_ollama("m", "s", "u", "http://x", 0)
        self.assertEqual(out, "{}")
        self.assertEqual(post.call_count, 2)

    def test_my_asks_bucket(self):
        items = [
            Item(type="task", summary="슬라이드 템플릿 보내기", status="확인 필요", owner="Aya", target_users=["Chris"], evidence_ids=[15, 16])
        ]
        authors = {15: ("Chris", "Aya, could you also send the slide template?"), 16: ("Aya", "前向きに検討します")}
        chris = {s["key"]: s["items"] for s in L.personalize(items, "Chris", (), authors)}
        aya = {s["key"]: s["items"] for s in L.personalize(items, "Aya", (), authors)}
        self.assertIn("my_asks", chris)
        self.assertNotIn("to_me", chris)
        self.assertIn("my_tasks", aya)

    def test_card_rules(self):
        win = [
            {"id": i, "user": u, "text": t}
            for i, (u, t) in enumerate(
                [
                    ("A", "예산 10만 원 어때요?"),
                    ("B", "좋아요"),
                    ("C", "賛成"),
                    ("A", "그럼 10만 원으로 확정!"),
                    ("A", "train or car?"),
                    ("B", "train"),
                    ("C", "car"),
                    ("D", "car"),
                    ("E", "train"),
                    ("B", "so 2-2, let's decide later"),
                    ("A", "空港は電車?"),
                    ("B", "たぶん電車"),
                    ("A", "B, can you send the form?"),
                    ("B", "Oops, not yet. I'll send it tomorrow"),
                    ("A", "C, can you book the room?"),
                    ("C", "前向きに検討します"),
                    ("D", "dinner place — let's circle back on Monday"),
                    ("A", "다음에 밥 한번 먹어요"),
                ],
                start=1,
            )
        ]
        items = [
            Item(type="decision", summary="예산", status="확정", evidence_ids=[1, 2, 3, 4, 10, 18]),
            Item(type="decision", summary="이동", status="보류", evidence_ids=[5, 6, 7, 8, 9, 10]),
            Item(type="decision", summary="공항", status="확정", evidence_ids=[11, 12]),
            Item(type="question", summary="서류", status="미결", target_users=["B"], evidence_ids=[13, 14]),
            Item(type="task", summary="방 예약", status="확정", owner="C", evidence_ids=[15, 16]),
        ]
        log = L.card_rules(items, win)
        st = {it.summary: it.status for it in items}
        self.assertEqual(st["예산"], "확정")
        self.assertNotIn(18, items[0].evidence_ids)
        self.assertEqual(st["이동"], "미결")
        self.assertEqual(st["공항"], "미결")
        self.assertEqual((items[3].type, items[3].status, items[3].owner), ("task", "확정", "B"))
        self.assertEqual(st["방 예약"], "확인 필요")
        added = items[5:]
        self.assertEqual([(it.status, it.evidence_ids) for it in added], [("보류", [17])])
        self.assertTrue(any(l.startswith("R6") for l in log))

    def test_detect_lang_zh(self):
        self.assertEqual(
            [L.detect_lang(t) for t in ["我们周五去吃火锅吧", "金曜日に行きましょう", "会議室を予約します", "다음 주 금요일", "ok"]],
            ["zh", "ja", "ja", "ko", "en"],
        )

    def test_card_rules_zh(self):
        win = [
            {"id": i, "user": u, "text": t}
            for i, (u, t) in enumerate(
                [
                    ("A", "预算每人十万韩元可以吗？"),
                    ("B", "可以"),
                    ("A", "那就这么定了"),
                    ("A", "坐火车还是开车？"),
                    ("B", "火车"),
                    ("C", "开车"),
                    ("B", "平票，以后再说"),
                    ("A", "机场坐地铁吗？"),
                    ("B", "大概坐地铁"),
                    ("A", "B，能不能帮我发一下表格？"),
                    ("B", "还没发，我明天发，交给我"),
                    ("A", "C，你能订一下会议室吗？"),
                    ("C", "我考虑一下"),
                    ("D", "晚饭的地方回头再定"),
                    ("A", "改天一起吃饭"),
                ],
                start=1,
            )
        ]
        items = [
            Item(type="decision", summary="预算", status="확정", evidence_ids=[1, 2, 3, 15]),
            Item(type="decision", summary="交通", status="보류", evidence_ids=[4, 5, 6, 7]),
            Item(type="decision", summary="机场", status="확정", evidence_ids=[8, 9]),
            Item(type="question", summary="表格", status="미결", target_users=["B"], evidence_ids=[10, 11]),
            Item(type="task", summary="会议室", status="확정", owner="C", evidence_ids=[12, 13]),
        ]
        L.card_rules(items, win)
        st = {it.summary: it.status for it in items}
        self.assertEqual(st["预算"], "확정")
        self.assertNotIn(15, items[0].evidence_ids)
        self.assertEqual(st["交通"], "미결")
        self.assertEqual(st["机场"], "미결")
        self.assertEqual((items[3].type, items[3].status, items[3].owner), ("task", "확정", "B"))
        self.assertEqual(st["会议室"], "확인 필요")
        self.assertEqual([(it.status, it.evidence_ids) for it in items[5:]], [("보류", [14])])

    def test_zh_regex_edges(self):
        self.assertFalse(L.COMMIT.search("我来不了"))
        self.assertFalse(L.COMMIT.search("我会考虑的"))
        self.assertTrue(L.HEDGE_REPLY.search("我会考虑的"))
        self.assertFalse(L.CONFIRM_WORD.search("确定吗？"))
        self.assertTrue(L.HEDGE_REPLY.search("再说吧") and not L.POSTPONE.search("再说吧"))
        self.assertTrue(L.POSTPONE.search("以后再说吧") and not L.HEDGE_REPLY.search("以后再说吧"))
        self.assertIn("还没有回复", L.unanswered_to([{"id": 1, "user": "A", "text": "B，能不能帮我订票？"}], "B", "zh")[0]["text"])
        for bad in ("I'll have to get back to you on that", "I'll consider it", "I'll see if I can", "I'll pass", "생각할게요", "검토하겠습니다"):
            self.assertFalse(L.COMMIT.search(bad), bad)
        for good in ("I'll send it by tomorrow", "I will handle the slides", "제가 예약할게요"):
            self.assertTrue(L.COMMIT.search(good), good)
        w = [
            {"id": 1, "user": "Aya", "text": "Chris, can you host next week?"},
            {"id": 2, "user": "Chris", "text": "I'll have to get back to you on that"},
        ]
        its = [Item(type="question", summary="사회 요청", status="미결", target_users=["Chris"], evidence_ids=[1, 2])]
        L.card_rules(its, w)
        self.assertNotEqual(its[0].status, "확정")
        wp = [
            {"id": 1, "user": "Kenji", "text": "ロゴの色はどうしますか？"},
            {"id": 2, "user": "Dana", "text": "Let's circle back on Monday"},
        ]
        itp = [Item(type="decision", summary="로고 색상", status="미결", evidence_ids=[1, 2])]
        L.card_rules(itp, wp)
        self.assertEqual(itp[0].status, "보류")

    def test_unanswered_skips_reply_to_later_question(self):
        win = [
            {"id": 1, "user": "Dana", "text": "Aya, which day works for you?"},
            {"id": 2, "user": "Chris", "text": "Aya, can you prepare the Q&A?"},
            {"id": 3, "user": "Aya", "text": "前向きに検討します"},
        ]
        self.assertEqual([r["evidence"] for r in L.unanswered_to(win, "Aya", "ja")], [[1]])

    def test_unanswered_and_personalize(self):
        msgs = L.build_messages(L.load_rows(W.get_store(), "G1"), {}, True)
        rule = L.unanswered_to(msgs, "민수", "ko")
        self.assertEqual([r["evidence"] for r in rule], [[3]])
        self.assertEqual(L.unanswered_to(msgs, "Haruto", "ja")[0]["evidence"], [5])
        items = [
            Item(type="question", summary="여권 질문", status="확정", target_users=["민수"], evidence_ids=[3]),
            Item(type="decision", summary="예산 45만 원", status="확정", evidence_ids=[1, 2]),
            Item(type="task", summary="민수가 할 일", status="미결", owner="민수", evidence_ids=[1]),
            Item(type="decision", summary="보류된 것", status="보류", evidence_ids=[4]),
        ]
        secs = {s["key"]: s["items"] for s in L.personalize(items, "민수", rule)}
        self.assertEqual([r["source"] for r in secs["to_me"]], ["rule"])
        self.assertEqual([r["text"] for r in secs["decided"]], ["예산 45만 원"])
        self.assertEqual([r["text"] for r in secs["my_tasks"]], ["민수가 할 일"])
        self.assertEqual([r["text"] for r in secs["hold"]], ["보류된 것"])

    def test_quote_storage_and_unanswered_reply_to(self):
        W.store(
            [
                {
                    "type": "message",
                    "webhookEventId": "QE1",
                    "timestamp": 2001,
                    "source": {"groupId": "GQ", "userId": "U1"},
                    "message": {"type": "text", "id": "QM1", "text": "민수: 발표 자료 초안 올렸어요"},
                },
                {
                    "type": "message",
                    "webhookEventId": "QE2",
                    "timestamp": 2002,
                    "source": {"groupId": "GQ", "userId": "U1"},
                    "message": {"type": "text", "id": "QM2", "text": "Alex: can you also add the budget slide?", "quotedMessageId": "QM1"},
                },
                {
                    "type": "message",
                    "webhookEventId": "QE3",
                    "timestamp": 2003,
                    "source": {"groupId": "GQ", "userId": "U1"},
                    "message": {"type": "text", "id": "QM3", "text": "Yuki: ランチどこにする？"},
                },
                {
                    "type": "message",
                    "webhookEventId": "QE4",
                    "timestamp": 2004,
                    "source": {"groupId": "GQ", "userId": "U1"},
                    "message": {"type": "text", "id": "QM4", "text": "민수: 라멘 좋아요", "quotedMessageId": "QM3"},
                },
            ]
        )
        msgs = L.build_messages(L.load_rows(W.get_store(), "GQ"), {}, prefix_mode=True)
        self.assertEqual(msgs[1].get("reply_to"), msgs[0]["id"])
        self.assertEqual(msgs[3].get("reply_to"), msgs[2]["id"])
        self.assertEqual([r["evidence"] for r in L.unanswered_to(msgs, "민수", "ko")], [[msgs[1]["id"]]])
        far = msgs + [
            {"id": 901, "user": "Yuki", "text": "a"},
            {"id": 902, "user": "Yuki", "text": "b"},
            {"id": 903, "user": "Yuki", "text": "c"},
            {"id": 904, "user": "Yuki", "text": "d"},
            {"id": 905, "user": "민수", "text": "네 추가할게요", "reply_to": msgs[1]["id"]},
        ]
        self.assertEqual(L.unanswered_to(far, "민수", "ko"), [])

    def test_evidence_narrowing_r2b_and_summary_alignment(self):
        self.assertEqual(R.norm_name("에마", ["민수", "Emma", "Haruto"]), "Emma")
        self.assertEqual(R.norm_name("엠마", ["민수", "Emma", "Haruto"]), "Emma")
        self.assertEqual(R.norm_name("하루토", ["민수", "Emma", "Haruto"]), "Haruto")
        self.assertEqual(R.norm_name("알렉스", ["민수", "Alex", "Haruto"]), "Alex")
        self.assertEqual(R.norm_name("민수", ["민수", "Emma"]), "민수")
        win = [
            {"id": 1, "user": "서준", "text": "리허설 목요일 저녁 어때요?"},
            {"id": 2, "user": "Kenji", "text": "大丈夫です"},
            {"id": 3, "user": "서준", "text": "그럼 목요일 7시로 확정!"},
            {"id": 4, "user": "Chris", "text": "서준, can you book the room?"},
            {"id": 5, "user": "Kenji", "text": "자료는 누가 정리하나요?"},
            {"id": 6, "user": "Aya", "text": "私がまとめます"},
            {"id": 7, "user": "Dana", "text": "brb"},
        ]
        items = [
            Item(type="decision", summary="리허설 날짜를 정해야 합니다.", status="확정", evidence_ids=[1, 2, 3, 4, 5, 6, 7]),
            Item(type="task", summary="자료 정리", status="확정", owner="Aya", evidence_ids=[5, 6]),
            Item(type="question", summary="세미나실 예약", status="확정", target_users=["서준"], evidence_ids=[4, 5, 6]),
        ]
        L.card_rules(items, win)
        self.assertEqual(items[0].evidence_ids, [1, 2, 3])
        self.assertEqual(items[2].status, "미결")
        self.assertEqual(L.align_summary("공항 이동 수단은 기차로 결정되었습니다.", "미결"), "공항 이동 수단 (기차)")
        self.assertEqual(L.align_summary("리허설 날짜를 정해야 합니다.", "확정"), "리허설 날짜 결정")
        self.assertEqual(L.align_summary("유니버셜 스튜디오 티켓 가격을 확인해 달라는 요청입니다.", "확정"), "유니버셜 스튜디오 티켓 가격 확인")
        items[0].evidence_ids = [1, 2, 3, 4]
        rule = L.unanswered_to(win, "서준", "ko")
        secs = {s["key"]: s["items"] for s in L.personalize(items, "서준", rule, {m["id"]: (m["user"], m["text"]) for m in win})}
        self.assertEqual([r["source"] for r in secs["to_me"]], ["rule"])
        self.assertEqual(secs["decided"][0]["evidence"], [1, 2, 3])

    def test_merge_adjacent_same_summary_and_status_translate(self):
        win = [
            {"id": 17, "user": "Kenji", "text": "打ち上げは来週にしましょうか"},
            {"id": 18, "user": "서준", "text": "좋아요, 뒤풀이 날짜는 나중에 정해요"},
        ]
        items = [
            Item(type="decision", summary="뒤풀이 날짜", status="보류", evidence_ids=[18]),
            Item(type="decision", summary="뒤풀이 날짜", status="미결", evidence_ids=[17]),
        ]
        merged = L._merge_adjacent_same_summary(items, win)
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0].status, merged[0].evidence_ids), ("보류", [17, 18]))
        seen_body = {}

        def fake_post(url, json=None, timeout=None):
            seen_body.update(json)
            m = mock.Mock()
            m.status_code = 200
            m.raise_for_status.return_value = None
            m.json.return_value = {"message": {"content": '{"translations": ["Slide template request"]}'}}
            return m

        with mock.patch.object(L.requests, "post", side_effect=fake_post):
            tr, _ = L.translate(["발표 슬라이드 템플릿 전송"], "en", ["Aya"], [], statuses=["check"])
        self.assertEqual(tr, ["Slide template request"])
        self.assertIn("확인 필요", seen_body["messages"][1]["content"])
        self.assertEqual(L.restore_names(["＜0>が保留中", "＜0＞确认"], ["서준"]), ["서준が保留中", "서준确认"])
        L._TRANSLATE_CACHE.clear()
        calls = []

        def fake_tr(texts, lang, names=(), context=(), statuses=None):
            calls.append((texts, lang))
            return [f"TR:{t}" for t in texts], 0.2

        with mock.patch.object(L, "translate", side_effect=fake_tr):
            r1, _ = L.cached_translate(["발표 자료 정리"], "ja", ["Aya"], ["資料"], statuses=["confirmed"])
            r2, t2 = L.cached_translate(["발표 자료 정리"], "ja", ["Aya"], ["資料"], statuses=["confirmed"])
        self.assertEqual((r1, r2, t2, len(calls)), (["TR:발표 자료 정리"], ["TR:발표 자료 정리"], 0.0, 1))

    def test_extended_rules_r4_r2c_r7_r11_r12_r13(self):
        win = [
            {"id": 1, "user": "健太", "text": "ニセコかルスツどっちにする？"},
            {"id": 2, "user": "さくら", "text": "いま2対2ですね😅"},
            {"id": 3, "user": "다은", "text": "드레스코드 네이비로 맞출까요?"},
            {"id": 4, "user": "수빈", "text": "ㅋㅋ 귀엽다"},
            {"id": 5, "user": "서준", "text": "리허설 언제 할까요?"},
            {"id": 6, "user": "하린", "text": "목요일 좋아요"},
            {"id": 7, "user": "陈浩", "text": "周四周五我都不确定"},
            {"id": 8, "user": "林小雨", "text": "下周再定吧"},
            {"id": 9, "user": "A", "text": "B, can you host next week?"},
            {"id": 10, "user": "B", "text": "I'll try to if I can"},
            {"id": 11, "user": "C", "text": "D, 토요일 올 수 있어?"},
            {"id": 12, "user": "D", "text": "토요일은 어려울 것 같아요"},
            {"id": 13, "user": "E", "text": "화요일에 점심 같이 먹어요"},
            {"id": 14, "user": "F", "text": "어디로 갈까요?", "reply_to": 13},
        ]
        items = [
            Item(type="decision", summary="스키장 선택", status="확정", evidence_ids=[1, 2]),
            Item(type="decision", summary="드레스코드", status="확정", evidence_ids=[3, 4]),
            Item(type="decision", summary="리허설 날짜", status="확정", evidence_ids=[5, 6, 7, 8]),
            Item(type="task", summary="사회자", status="확정", owner="B", evidence_ids=[9, 10]),
            Item(type="decision", summary="토요일 모임", status="확정", evidence_ids=[11, 12]),
            Item(type="question", summary="점심 장소", status="미결", target_users=[], evidence_ids=[14]),
        ]
        log = L.card_rules(items, win)
        self.assertEqual(items[0].status, "미결")
        self.assertEqual(items[1].status, "미결")
        self.assertEqual(items[2].status, "보류")
        self.assertEqual(items[3].status, "미결")
        self.assertEqual(items[4].status, "미결")
        self.assertEqual(items[5].target_users, ["E"])
        self.assertTrue(any(l.startswith("R4") for l in log))
        self.assertTrue(any(l.startswith("R2c") for l in log))


class Api(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="liveapi_")
        self._orig_prefix = os.environ.get("LIVE_PREFIX_MODE")
        self._orig_verify = S.verify_token
        self._orig_make_card = L.make_card
        os.environ["LIVE_PREFIX_MODE"] = "1"
        W.configure_store(os.path.join(self.tmp, "messages.db"))
        S.configure_report_store(os.path.join(self.tmp, "reports.db"))
        _seed_default_group()

        self.calls = []
        S.verify_token = (
            lambda tok: (_ for _ in ()).throw(S.HTTPException(401, "bad"))
            if tok != "good"
            else {"user_id": "U1", "display_name": "김기범"}
        )

        def fake_make_card(**kw):
            self.calls.append(kw)
            time.sleep(0.05)
            return {"viewer": kw["viewer"], "lang": kw["lang"], "sections": [], "since": kw["last_opened_ts"]}

        L.make_card = fake_make_card
        S.JOBS.clear()
        S.LAST_GOOD.clear()
        S.DEMO.update(status="idle", group_id=None, cards={}, progress="", at=None)
        self.c = TestClient(S.app)

    def tearDown(self):
        S.verify_token = self._orig_verify
        L.make_card = self._orig_make_card
        S.JOBS.clear()
        S.LAST_GOOD.clear()
        W.configure_store(None)
        S.configure_report_store(None)
        L.clear_caches()
        if self._orig_prefix is None:
            os.environ.pop("LIVE_PREFIX_MODE", None)
        else:
            os.environ["LIVE_PREFIX_MODE"] = self._orig_prefix
        shutil.rmtree(self.tmp, ignore_errors=True)

    def poll(self, body):
        for _ in range(50):
            j = self.c.post("/api/live/card", json=body).json()
            if j["status"] != "running":
                return j
            time.sleep(0.02)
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
        self.assertIsNotNone(j["card"]["since"])
        n = len(self.calls)
        self.poll({"access_token": "good", "persona": "Yuki", "mode": "away"})
        self.assertEqual(len(self.calls), n)

    def test_failure_returns_last_good_card(self):
        body = {"access_token": "good", "persona": "Yuki", "mode": "recent"}
        good = self.poll(body)
        self.assertEqual(good["status"], "done")
        S.JOBS.clear()
        L.make_card = lambda **kw: (_ for _ in ()).throw(RuntimeError("ollama down"))
        j = self.poll(body)
        self.assertEqual((j["status"], j.get("stale")), ("done", True))
        self.assertEqual(j["card"], good["card"])
        S.LAST_GOOD.clear()
        S.JOBS.clear()
        self.assertEqual(self.poll(body)["status"], "error")

    def test_demo_api_is_local_only(self):
        self.assertEqual(self.c.get("/api/demo/status", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 403)
        self.assertEqual(self.c.get("/demo/", headers={"cf-connecting-ip": "1.2.3.4"}).status_code, 403)
        self.assertEqual(self.c.get("/api/demo/cards").status_code, 200)
        self.assertEqual(self.c.get("/api/demo/experiments").status_code, 200)
        self.assertEqual(self.c.get("/api/demo/showcase/bundle").status_code, 200)
        self.assertEqual(self.c.post("/api/demo/showcase/sync", json={"type": "STATE", "mode": "demo90", "act": 1}).status_code, 200)
        self.assertEqual(self.c.get("/api/demo/showcase/state").json()["act"], 1)
        self.assertTrue(S.LIVE_STREAM_LOCK.acquire(blocking=False))
        try:
            self.assertEqual(self.c.post("/api/demo/showcase/live-stream").status_code, 409)
        finally:
            S.LIVE_STREAM_LOCK.release()

    def test_warm_rerolls_extraction(self):
        L._EXTRACT_CACHE["old"] = "stale"  # type: ignore[assignment]
        S._warm("G1")
        self.assertNotIn("old", L._EXTRACT_CACHE)
        self.assertEqual(S.DEMO["status"], "done")
        self.assertEqual(set(S.DEMO["cards"]), {"민수", "Alex", "Yuki", "Emma"})

    def test_no_group(self):
        S.verify_token = lambda tok: {"user_id": "U_none", "display_name": "x"}
        self.assertEqual(self.c.post("/api/live/me", json={"access_token": "t"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
