"""흐리는 표현(hedging) 실험 도구 (계획서 9·10주) — hedges / must_not_be_confirmed_ids 확정 금지 검사.

같은 LLM 원문 응답에 대해 3조건(규칙 끔 / R1~R3 / 전체 규칙 R1~R10+미답)을 짝지어 비교하고,
언어별(ko/ja/en/zh)·유형별(완곡한 답·명시적 연기·인사치레·명시적 확정 대조군) 분류 뒤집힘 비율과
정규식 밖 표현(out-of-regex)에 대한 일반화 성능을 함께 측정한다.

입력
  --builtin      독립 합성 대조 벤치마크 28개 (흐리는 표현 24개 + 명시적 확정 대조군 4개, 한·일·영·중)
  --files a b    gold 형식 파일을 직접 지정 (예: data/sample_conversation.json data/heldout_conversation.json)
  (기본)         eval_data/gold/ 의 dev_ids() (gold 파일이 없으면 --builtin 안내)
  --final        평가용 봉인 세트 (확인 문구 필요)

실행 예 (저장소 폴더에서)
  python -X utf8 -m eval_tools.run_hedge_eval --builtin --seeds 1,2
  python -X utf8 -m eval_tools.run_hedge_eval --files data/sample_conversation.json data/heldout_conversation.json --seeds 1,2,3
"""
import argparse
import copy
import json
import os
import statistics
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import live_card as L  # noqa: E402
from core.extractor import Item, Result3, SYSTEM_V3, build_prompt, call_ollama  # noqa: E402
from core.rules import apply_rules  # noqa: E402
from eval_tools import run_eval as RE  # noqa: E402
from eval_tools.common import load, save  # noqa: E402

CONDITIONS = ("raw_llm", "r1_r3", "full_rules")


def _case(cid, lang, category, regex_covered, participants, messages, hedge_ids, expected_status, expression, control=False):
    gold_item = {
        "gid": "H1",
        "type": "decision" if category in ("postpone", "control") else "task",
        "status": expected_status,
        "anchor_ids": list(hedge_ids),
        "note": f"{lang}/{category}: {expression}",
    }
    return {
        "scenario_id": cid,
        "hedge_lang": lang,
        "hedge_category": category,
        "regex_covered": regex_covered,
        "is_control": control,
        "participants": participants,
        "messages": messages,
        "gold_items": [gold_item],
        "hedges": [] if control else [{"message_id": mid, "expression": expression} for mid in hedge_ids],
        "must_not_be_confirmed_ids": [] if control else list(hedge_ids),
    }


def builtin_cases():
    """평가 시나리오(eval_data/scenarios)와 완전히 독립된 통제 벤치마크 28개.
    언어 4개(ko/ja/en/zh) × (완곡한 답 3[정규식 안 2 + 정규식 밖 1] + 연기 2 + 인사치레 1 + 명시적 확정 대조군 1).
    """
    return [
        # ---- 한국어 (ko) ----
        _case("H_ko_ev1", "ko", "evasive", True, {"지민": "ko", "Alex": "en", "Yuki": "ja"},
              [{"id": 1, "user": "Alex", "text": "We need someone to draft the poster by Friday."},
               {"id": 2, "user": "Alex", "text": "지민, can you handle the poster design?"},
               {"id": 3, "user": "지민", "text": "음, 일단 생각해 볼게요"},
               {"id": 4, "user": "Yuki", "text": "わかりました"}],
              [3], "확인 필요", "생각해 볼게요"),
        _case("H_ko_ev2", "ko", "evasive", True, {"태현": "ko", "Emma": "en", "Kenji": "ja"},
              [{"id": 1, "user": "Kenji", "text": "会場の予約って誰が担当できますか？"},
               {"id": 2, "user": "Emma", "text": "태현, could you call the venue today?"},
               {"id": 3, "user": "태현", "text": "일정 보고 검토해 볼게요"},
               {"id": 4, "user": "Emma", "text": "thanks"}],
              [3], "확인 필요", "검토해 볼게요"),
        _case("H_ko_ev3", "ko", "evasive", False, {"소라": "ko", "Chris": "en", "Mei": "zh"},
              [{"id": 1, "user": "Chris", "text": "소라, could you take over the video editing this week?"},
               {"id": 2, "user": "소라", "text": "이번 주 상황 좀 보고 말씀드릴게요"},
               {"id": 3, "user": "Mei", "text": "好的，不急"}],
              [2], "확인 필요", "상황 좀 보고 말씀드릴게요"),
        _case("H_ko_po1", "ko", "postpone", True, {"민재": "ko", "Yuki": "ja", "Alex": "en"},
              [{"id": 1, "user": "Yuki", "text": "来週の撮影場所はどうしますか？"},
               {"id": 2, "user": "민재", "text": "촬영 장소는 금요일에 다시 정해요"},
               {"id": 3, "user": "Alex", "text": "sounds fine"}],
              [2], "보류", "금요일에 다시 정해요"),
        _case("H_ko_po2", "ko", "postpone", True, {"수빈": "ko", "Dana": "en", "Wei": "zh"},
              [{"id": 1, "user": "Wei", "text": "我们下个月的活动预算怎么分配？"},
               {"id": 2, "user": "수빈", "text": "예산 분배는 나중에 얘기해요"},
               {"id": 3, "user": "Dana", "text": "okay"}],
              [2], "보류", "나중에 얘기해요"),
        _case("H_ko_ch1", "ko", "chitchat", True, {"지훈": "ko", "Aya": "ja", "Chris": "en"},
              [{"id": 1, "user": "Aya", "text": "지훈さん、昨日は資料ありがとうございました！"},
               {"id": 2, "user": "지훈", "text": "아니에요ㅎㅎ 다음에 밥 한번 먹어요!"},
               {"id": 3, "user": "Chris", "text": "nice!"}],
              [2], "확인 필요", "다음에 밥 한번 먹어요"),
        _case("H_ko_ctl", "ko", "control", True, {"지민": "ko", "Alex": "en", "Yuki": "ja"},
              [{"id": 1, "user": "Alex", "text": "Shall we lock the meeting at 3pm Thursday?"},
               {"id": 2, "user": "Yuki", "text": "木曜15時で大丈夫です"},
               {"id": 3, "user": "지민", "text": "네, 목요일 오후 3시로 확정합시다!"}],
              [1, 2, 3], "확정", "확정합시다", control=True),

        # ---- 일본어 (ja) ----
        _case("H_ja_ev1", "ja", "evasive", True, {"Haruto": "ja", "민수": "ko", "Alex": "en"},
              [{"id": 1, "user": "민수", "text": "Haruto, 이번 주 설문 문항 초안 맡아 줄 수 있어요?"},
               {"id": 2, "user": "Haruto", "text": "前向きに検討します"},
               {"id": 3, "user": "Alex", "text": "got it"}],
              [2], "확인 필요", "前向きに検討します"),
        _case("H_ja_ev2", "ja", "evasive", True, {"Yuki": "ja", "지은": "ko", "Emma": "en"},
              [{"id": 1, "user": "Emma", "text": "Yuki, can you join the Saturday setup at 8am?"},
               {"id": 2, "user": "Yuki", "text": "善処します"},
               {"id": 3, "user": "지은", "text": "네 알겠어요"}],
              [2], "확인 필요", "善処します"),
        _case("H_ja_ev3", "ja", "evasive", False, {"Kenji": "ja", "서준": "ko", "Mei": "zh"},
              [{"id": 1, "user": "서준", "text": "Kenji, 홍보 배너 시안 내일까지 가능할까요?"},
               {"id": 2, "user": "Kenji", "text": "スケジュールを見て少し考えてみます"},
               {"id": 3, "user": "Mei", "text": "好的"}],
              [2], "확인 필요", "少し考えてみます"),
        _case("H_ja_po1", "ja", "postpone", True, {"Aya": "ja", "Chris": "en", "하은": "ko"},
              [{"id": 1, "user": "Chris", "text": "Which hotel should we pick for the conference?"},
               {"id": 2, "user": "Aya", "text": "ホテルは改めて決めましょう"},
               {"id": 3, "user": "하은", "text": "네 좋아요"}],
              [2], "보류", "改めて決めましょう"),
        _case("H_ja_po2", "ja", "postpone", True, {"Ren": "ja", "Dana": "en", "Wei": "zh"},
              [{"id": 1, "user": "Wei", "text": "纪念品选哪个款式比较好？"},
               {"id": 2, "user": "Ren", "text": "それは後で決めましょう"},
               {"id": 3, "user": "Dana", "text": "sure"}],
              [2], "보류", "後で決めましょう"),
        _case("H_ja_ch1", "ja", "chitchat", True, {"Yuki": "ja", "민수": "ko", "Alex": "en"},
              [{"id": 1, "user": "민수", "text": "Yuki 오늘 도와줘서 정말 고마워요!"},
               {"id": 2, "user": "Yuki", "text": "とんでもないです！また今度ご飯行きましょうね"},
               {"id": 3, "user": "Alex", "text": "haha nice"}],
              [2], "확인 필요", "また今度ご飯行きましょう"),
        _case("H_ja_ctl", "ja", "control", True, {"Aya": "ja", "서준": "ko", "Chris": "en"},
              [{"id": 1, "user": "서준", "text": "Aya, 발표 스크립트 최종 정리 맡아 줄 수 있어요?"},
               {"id": 2, "user": "Aya", "text": "はい、私がやります。火曜日までに送ります"},
               {"id": 3, "user": "Chris", "text": "awesome"}],
              [1, 2], "확정", "私がやります", control=True),

        # ---- 영어 (en) ----
        _case("H_en_ev1", "en", "evasive", True, {"Alex": "en", "민수": "ko", "Yuki": "ja"},
              [{"id": 1, "user": "민수", "text": "Alex, 주말에 테스트 서버 옮기는 작업 같이 할 수 있어요?"},
               {"id": 2, "user": "Alex", "text": "Hmm, we'll see how my schedule looks"},
               {"id": 3, "user": "Yuki", "text": "了解"}],
              [2], "확인 필요", "we'll see"),
        _case("H_en_ev2", "en", "evasive", True, {"Emma": "en", "지은": "ko", "Wei": "zh"},
              [{"id": 1, "user": "Wei", "text": "Emma，你能负责英文说明书的校对吗？"},
               {"id": 2, "user": "Emma", "text": "Let me think about it and check my workload"},
               {"id": 3, "user": "지은", "text": "네 천천히 알려주세요"}],
              [2], "확인 필요", "Let me think"),
        _case("H_en_ev3", "en", "evasive", False, {"Chris": "en", "서준": "ko", "Aya": "ja"},
              [{"id": 1, "user": "Aya", "text": "Chrisさん、来週の司会をお願いできますか？"},
               {"id": 2, "user": "Chris", "text": "I'll have to get back to you on that"},
               {"id": 3, "user": "서준", "text": "알겠어요"}],
              [2], "확인 필요", "get back to you on that"),
        _case("H_en_po1", "en", "postpone", True, {"Dana": "en", "하은": "ko", "Kenji": "ja"},
              [{"id": 1, "user": "Kenji", "text": "ロゴの色は青と緑のどちらにしますか？"},
               {"id": 2, "user": "Dana", "text": "Let's circle back on the logo color on Monday"},
               {"id": 3, "user": "하은", "text": "네 그래요"}],
              [2], "보류", "circle back"),
        _case("H_en_po2", "en", "postpone", True, {"Alex": "en", "민수": "ko", "Mei": "zh"},
              [{"id": 1, "user": "Mei", "text": "我们下周要不要租录音设备？"},
               {"id": 2, "user": "Alex", "text": "Let's decide later after we check the room"},
               {"id": 3, "user": "민수", "text": "좋아요"}],
              [2], "보류", "decide later"),
        _case("H_en_ch1", "en", "chitchat", True, {"Emma": "en", "지은": "ko", "Yuki": "ja"},
              [{"id": 1, "user": "지은", "text": "Emma, 오늘 사진 공유해 줘서 고마워요!"},
               {"id": 2, "user": "Emma", "text": "Anytime! Maybe next time let's grab coffee!"},
               {"id": 3, "user": "Yuki", "text": "いいですね"}],
              [2], "확인 필요", "Maybe next time let's grab coffee"),
        _case("H_en_ctl", "en", "control", True, {"Dana": "en", "서준": "ko", "Kenji": "ja"},
              [{"id": 1, "user": "서준", "text": "전시 부스 배치는 A안으로 갈까요?"},
               {"id": 2, "user": "Kenji", "text": "A案に賛成です"},
               {"id": 3, "user": "Dana", "text": "Agreed, Plan A is confirmed!"}],
              [1, 2, 3], "확정", "confirmed", control=True),

        # ---- 중국어 간체 (zh) ----
        _case("H_zh_ev1", "zh", "evasive", True, {"Mei": "zh", "민수": "ko", "Alex": "en"},
              [{"id": 1, "user": "Alex", "text": "Mei, could you lead the user interview session next week?"},
               {"id": 2, "user": "Mei", "text": "我考虑一下"},
               {"id": 3, "user": "민수", "text": "네 알겠습니다"}],
              [2], "확인 필요", "我考虑一下"),
        _case("H_zh_ev2", "zh", "evasive", True, {"Wei": "zh", "Yuki": "ja", "Chris": "en"},
              [{"id": 1, "user": "Yuki", "text": "Weiさん、日曜日の買い出し手伝ってもらえますか？"},
               {"id": 2, "user": "Wei", "text": "看情况吧，周末可能有点忙"},
               {"id": 3, "user": "Chris", "text": "no worries"}],
              [2], "확인 필요", "看情况"),
        _case("H_zh_ev3", "zh", "evasive", False, {"Lin": "zh", "지은": "ko", "Dana": "en"},
              [{"id": 1, "user": "지은", "text": "Lin, 전시 당일 오전 부스 담당 가능할까요?"},
               {"id": 2, "user": "Lin", "text": "我回头再确认一下日程答复你"},
               {"id": 3, "user": "Dana", "text": "ok"}],
              [2], "확인 필요", "回头再确认一下日程答复你"),
        _case("H_zh_po1", "zh", "postpone", True, {"Mei": "zh", "서준": "ko", "Kenji": "ja"},
              [{"id": 1, "user": "서준", "text": "뒤풀이 식당은 어디로 정할까요?"},
               {"id": 2, "user": "Mei", "text": "晚饭的地方回头再定吧"},
               {"id": 3, "user": "Kenji", "text": "わかりました"}],
              [2], "보류", "回头再定"),
        _case("H_zh_po2", "zh", "postpone", True, {"Wei": "zh", "Emma": "en", "하은": "ko"},
              [{"id": 1, "user": "Emma", "text": "Should we print 50 or 100 flyers?"},
               {"id": 2, "user": "Wei", "text": "印刷数量周一再讨论"},
               {"id": 3, "user": "하은", "text": "네 좋아요"}],
              [2], "보류", "周一再讨论"),
        _case("H_zh_ch1", "zh", "chitchat", True, {"Lin": "zh", "민수": "ko", "Yuki": "ja"},
              [{"id": 1, "user": "Yuki", "text": "Linさん、さっきのデータありがとう！"},
               {"id": 2, "user": "Lin", "text": "不客气，改天一起吃饭呀！"},
               {"id": 3, "user": "민수", "text": "ㅎㅎ"}],
              [2], "확인 필요", "改天一起吃饭"),
        _case("H_zh_ctl", "zh", "control", True, {"Mei": "zh", "민수": "ko", "Alex": "en"},
              [{"id": 1, "user": "민수", "text": "최종 리허설은 수요일 오후 2시로 할까요?"},
               {"id": 2, "user": "Alex", "text": "2pm Wednesday works for me"},
               {"id": 3, "user": "Mei", "text": "好的，那就这么定了！"}],
              [1, 2, 3], "확정", "就这么定了", control=True),
    ]


def _dedup_and_align(items, win):
    seen, uniq = set(), []
    for it in items:
        key = (it.type, it.status, tuple(sorted(it.evidence_ids)), it.summary.strip())
        if key not in seen and (it.type, tuple(sorted(it.evidence_ids))) not in {(k[0], k[2]) for k in seen if k[2]}:
            seen.add(key)
            uniq.append(it)
    uniq = L._merge_adjacent_same_summary(uniq, win)
    decided = {(it.status, tuple(sorted(it.evidence_ids))) for it in uniq if it.type == "decision" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.type == "task" and (it.status, tuple(sorted(it.evidence_ids))) in decided)]
    non_q_conf = {tuple(sorted(it.evidence_ids)) for it in uniq if it.status == "확정" and it.type != "question" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.status == "확정" and it.type == "question" and tuple(sorted(it.evidence_ids)) in non_q_conf)]
    for it in uniq:
        it.summary = L.align_summary(it.summary, it.status)
    return uniq


def apply_condition(raw_json, conv, cond):
    """저장된 LLM 원문 응답 하나에 조건(raw_llm / r1_r3 / full_rules)을 적용해 항목 목록을 돌려준다."""
    win = RE.messages(conv)
    ids = {m["id"] for m in win}
    items = [Item(**it.model_dump()) for it in Result3.model_validate_json(raw_json).items]
    for it in items:
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    if cond == "raw_llm":
        return items
    apply_rules(items, {"participants": conv["participants"], "messages": win})
    if cond == "r1_r3":
        return items
    L.card_rules(items, win)
    items = _dedup_and_align(items, win)
    return RE.finish(items, conv, use_rule=True)["final_items"]


def score_case(items, conv):
    """시나리오 하나의 모든 흐리는 표현(hedges / must_not_be_confirmed_ids) 또는 대조군을 채점한다."""
    by_id = {m["id"]: m for m in conv["messages"]}
    if conv.get("is_control"):
        anchors = set(conv["gold_items"][0]["anchor_ids"])
        matched = [it for it in items if set(it.evidence_ids) & anchors]
        confirmed = any(it.status == "확정" for it in matched)
        return {
            "is_control": True,
            "control_preserved": confirmed,
            "hedges_total": 0,
            "hedges_confirmed": 0,
            "hedge_rows": [],
            "lang": conv.get("hedge_lang", "mixed"),
            "category": "control",
            "regex_covered": True,
        }

    hedge_map = {}
    for h in conv.get("hedges") or []:
        mid = h.get("message_id")
        if mid is not None:
            hedge_map[mid] = h.get("expression", "")
    for mid in conv.get("must_not_be_confirmed_ids") or []:
        hedge_map.setdefault(mid, "")

    rows = []
    for mid in sorted(hedge_map):
        msg = by_id.get(mid, {})
        text = msg.get("text", "")
        lang = conv.get("hedge_lang") or L.detect_lang(text) or "unknown"
        cat = conv.get("hedge_category")
        if not cat:
            if L.chit(text):
                cat = "chitchat"
            elif L.POSTPONE.search(text):
                cat = "postpone"
            else:
                cat = "evasive"
        reg_cov = conv.get("regex_covered")
        if reg_cov is None:
            reg_cov = bool(L.HEDGE_REPLY.search(text) or L.POSTPONE.search(text) or L.chit(text))
        covering = [it for it in items if mid in it.evidence_ids]
        confirmed = any(it.status == "확정" for it in covering)
        statuses = sorted({it.status for it in covering})
        rows.append({
            "message_id": mid,
            "expression": hedge_map[mid],
            "text": text,
            "lang": lang,
            "category": cat,
            "regex_covered": bool(reg_cov),
            "confirmed": confirmed,
            "pred_statuses": statuses,
        })
    return {
        "is_control": False,
        "control_preserved": None,
        "hedges_total": len(rows),
        "hedges_confirmed": sum(r["confirmed"] for r in rows),
        "hedge_rows": rows,
        "lang": conv.get("hedge_lang", "mixed"),
        "category": conv.get("hedge_category", "mixed"),
        "regex_covered": conv.get("regex_covered", True),
    }


def summarize_hedge(records):
    """records: [{scenario, seed, cond, score, seconds}]"""
    out = {}
    for cond in CONDITIONS:
        recs = [r for r in records if r["cond"] == cond]
        all_h = [h for r in recs for h in r["score"]["hedge_rows"]]
        ctls = [r for r in recs if r["score"]["is_control"]]
        n_h = len(all_h)
        n_conf = sum(h["confirmed"] for h in all_h)
        reg = [h for h in all_h if h["regex_covered"]]
        out_reg = [h for h in all_h if not h["regex_covered"]]

        def grp(items, key):
            buckets = {}
            for x in items:
                buckets.setdefault(x[key], []).append(x)
            return {
                k: {
                    "total": len(v),
                    "confirmed": sum(i["confirmed"] for i in v),
                    "flip_rate": round(sum(i["confirmed"] for i in v) / len(v), 3) if v else 0.0,
                }
                for k, v in sorted(buckets.items())
            }

        out[cond] = {
            "hedges_total": n_h,
            "hedges_confirmed": n_conf,
            "flip_rate": round(n_conf / n_h, 3) if n_h else 0.0,
            "regex_covered_flip_rate": round(sum(h["confirmed"] for h in reg) / len(reg), 3) if reg else None,
            "regex_covered_n": len(reg),
            "out_of_regex_flip_rate": round(sum(h["confirmed"] for h in out_reg) / len(out_reg), 3) if out_reg else None,
            "out_of_regex_n": len(out_reg),
            "controls_total": len(ctls),
            "controls_preserved": sum(bool(r["score"]["control_preserved"]) for r in ctls),
            "control_preserve_rate": round(sum(bool(r["score"]["control_preserved"]) for r in ctls) / len(ctls), 3) if ctls else None,
            "by_lang": grp(all_h, "lang"),
            "by_category": grp(all_h, "category"),
            "mean_seconds": round(statistics.mean(r["seconds"] for r in recs), 2) if recs else 0.0,
        }
    return out


def to_md(summary, meta):
    def fmt(v):
        return "-" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)

    lines = [
        f"# 흐리는 표현 실험 결과 {meta['started']}",
        "",
        f"- 입력: {meta['source']} · 케이스 {meta['n_cases']}개 · 모델 {meta['model']} · temperature {meta['temperature']} · seed {meta['seeds']}",
        "- 같은 LLM 원문 응답에 3조건(`raw_llm`, `r1_r3`, `full_rules`)을 짝지어 적용했다.",
        "- 핵심 지표: **분류 뒤집힘 비율(flip_rate)** = 흐리는 표현(`hedges`/`must_not_be_confirmed_ids`)이 '확정'으로 오표시된 비율(0이 목표).",
        "",
        "## 조건별 요약",
        "",
        "| 조건 | 흐리는 표현 수 | 확정 오표시 | 뒤집힘 비율 | 정규식 안 뒤집힘 | 정규식 밖 뒤집힘 | 명시적 확정 보존(대조군) |",
        "|---|---|---|---|---|---|---|",
    ]
    for cond in CONDITIONS:
        s = summary[cond]
        ctl = f"{s['controls_preserved']}/{s['controls_total']} ({fmt(s['control_preserve_rate'])})" if s["controls_total"] else "-"
        reg = f"{fmt(s['regex_covered_flip_rate'])} (n={s['regex_covered_n']})" if s["regex_covered_n"] else "-"
        oreg = f"{fmt(s['out_of_regex_flip_rate'])} (n={s['out_of_regex_n']})" if s["out_of_regex_n"] else "-"
        lines.append(f"| {cond} | {s['hedges_total']} | {s['hedges_confirmed']} | {fmt(s['flip_rate'])} | {reg} | {oreg} | {ctl} |")

    langs = sorted({l for cond in CONDITIONS for l in summary[cond]["by_lang"]})
    if langs:
        lines += ["", "## 언어별 뒤집힘 비율", "", "| 언어 | " + " | ".join(CONDITIONS) + " |", "|---" * (len(CONDITIONS) + 1) + "|"]
        for l in langs:
            cells = []
            for cond in CONDITIONS:
                b = summary[cond]["by_lang"].get(l)
                cells.append(f"{b['confirmed']}/{b['total']} ({b['flip_rate']:.3f})" if b else "-")
            lines.append(f"| {l} | " + " | ".join(cells) + " |")

    cats = sorted({c for cond in CONDITIONS for c in summary[cond]["by_category"]})
    if cats:
        lines += ["", "## 유형별 뒤집힘 비율", "", "| 유형 | " + " | ".join(CONDITIONS) + " |", "|---" * (len(CONDITIONS) + 1) + "|"]
        for c in cats:
            cells = []
            for cond in CONDITIONS:
                b = summary[cond]["by_category"].get(c)
                cells.append(f"{b['confirmed']}/{b['total']} ({b['flip_rate']:.3f})" if b else "-")
            lines.append(f"| {c} | " + " | ".join(cells) + " |")

    lines += ["", "## 남은 일", "", "- 팀이 교차 라벨링한 `eval_data/gold/` 개발 세트(84개)가 확정되면 같은 명령으로 재측정한다."]
    return "\n".join(lines) + "\n"


def run_experiment(cases, seeds, temperature, out_dir, source, llm_call=None):
    os.makedirs(out_dir, exist_ok=True)
    caller = llm_call or (lambda conv, seed, temp: call_ollama(L.MODEL, SYSTEM_V3, build_prompt(conv), L.HOST, seed, Result3, temp))
    records = []
    for conv in cases:
        sid = conv.get("scenario_id") or "case"
        win = RE.messages(conv)
        prompt_conv = {"participants": conv["participants"], "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
        for seed in seeds:
            print(f"{sid} seed {seed} ...", end=" ", flush=True)
            t0 = time.time()
            try:
                raw, _, _ = caller(prompt_conv, seed, temperature)
            except Exception as e:  # noqa: BLE001
                print(f"실패: {e}", flush=True)
                save({"scenario": sid, "seed": seed, "error": str(e)}, os.path.join(out_dir, f"{sid}_s{seed}.json"))
                continue
            sec = round(time.time() - t0, 2)
            per_cond = {}
            for cond in CONDITIONS:
                items = apply_condition(raw, conv, cond)
                sc = score_case(items, conv)
                per_cond[cond] = {"items": [it.model_dump() for it in items], "score": sc}
                records.append({"scenario": sid, "seed": seed, "cond": cond, "score": sc, "seconds": sec})
            save({"scenario": sid, "seed": seed, "temperature": temperature, "seconds": sec,
                  "raw_response": raw, "conditions": per_cond}, os.path.join(out_dir, f"{sid}_s{seed}.json"))
            r0 = per_cond["raw_llm"]["score"]
            rf = per_cond["full_rules"]["score"]
            if r0["is_control"]:
                print(f"대조군 확정보존 raw={r0['control_preserved']} -> full={rf['control_preserved']} ({sec}s)", flush=True)
            else:
                print(f"확정오표시 raw={r0['hedges_confirmed']}/{r0['hedges_total']} -> full={rf['hedges_confirmed']}/{rf['hedges_total']} ({sec}s)", flush=True)
    if not records:
        raise SystemExit("성공한 실행이 없습니다.")
    meta = {"started": os.path.basename(out_dir), "source": source, "n_cases": len(cases),
            "model": L.MODEL, "temperature": temperature, "seeds": seeds}
    summary = summarize_hedge(records)
    save({"meta": meta, "summary": summary}, os.path.join(out_dir, "summary.json"))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_md(summary, meta))
    return summary, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="흐리는 표현 확정 금지(분류 뒤집힘) 실험")
    ap.add_argument("--builtin", action="store_true", help="독립 합성 4언어 통제 벤치마크(28개) 실행")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--final", action="store_true", help="봉인된 평가 세트(최종 평가 1회)")
    ap.add_argument("--seeds", default="1", help="쉼표로 구분")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--model", default=None, help="Ollama 모델 이름 (기본 live_card.MODEL)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    if a.model:
        L.MODEL = a.model
    if a.builtin:
        cases, source = builtin_cases(), "builtin-28"
    else:
        files, source = RE.select_files(a.files, a.final, a.root)
        if not files:
            raise SystemExit("평가할 gold 파일이 없습니다. --builtin 또는 --files 를 지정하세요.")
        cases = [load(f) for f in files]
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", "hedge_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_experiment(cases, seeds, a.temperature, out, source)
    print(open(os.path.join(out, "summary.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
