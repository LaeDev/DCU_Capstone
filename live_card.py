"""실제 LINE 그룹 대화 -> 사람별 카드 (PoC)

웹훅이 저장한 메시지(poc1_messages.db)를 읽어 v3 프롬프트(대화 전체 한 번, temperature 0)로 질문·할 일·결정을 뽑고,
보는 사람 기준으로 '내게 온 것 / 내 할 일 / 정해진 것 / 아직 안 정해진 것 / 보류'로 나눈 뒤 보는 사람 언어로 옮긴다.

자리를 비운 사이 = 마지막으로 카드를 연 뒤. 처음이면 마지막으로 말한 뒤. 메시지가 3개 미만이면 최근 대화.
시험 모드(prefix_mode): 한 계정으로 여러 사람을 흉내 낼 수 있도록 "이름: 내용" 형식의 메시지는 그 이름이 말한 것으로 본다.
"""
import copy
import json
import os
import re
import sqlite3
import time
from collections import Counter

import requests

import poc2_v2
from poc2_extract import Item, build_prompt
from poc2_v2 import SYSTEM_V3, Result3, apply_rules, call_ollama

MODEL = os.environ.get("CARD_MODEL", "qwen3:8b")
# localhost 로 쓰면 Windows가 IPv6(::1)부터 시도해 요청마다 약 2초를 기다린다 (Ollama는 127.0.0.1 에서만 받음)
HOST = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MAX_MESSAGES = 60
RECENT = 40

HANGUL = re.compile(r"[\uac00-\ud7a3]")
KANA = re.compile(r"[\u3040-\u30ff]")
KANJI = re.compile(r"[\u4e00-\u9fff]")
LATIN = re.compile(r"[A-Za-z]")
SPEAKER = re.compile(r"^\s*([^\s:\uff1a\[\]]{1,20})\s*[:\uff1a]\s*(\S.*)$", re.S)
STATUS_KEY = {"확정": "confirmed", "미결": "open", "보류": "hold", "확인 필요": "check"}
LANG_NAME = {"ja": "일본어", "en": "영어", "zh": "중국어(간체)"}
ASKING = re.compile(r"[?\uff1f]|주세요|줄 수 있|해줄래|해 줄래|ください|お願い|can you|could you|would you|please|请|麻烦|能不能|帮我", re.I)
UNANSWERED = {"ko": "{who}이(가) 나에게 물었는데 아직 답하지 않았어요: \u201c{text}\u201d",
              "ja": "{who}さんからの質問・依頼にまだ返事していません：\u300c{text}\u300d",
              "en": "{who} asked you something and you haven't replied yet: \u201c{text}\u201d",
              "zh": "{who}\u95ee\u4e86\u4f60\u95ee\u9898\u6216\u63d0\u4e86\u8bf7\u6c42\uff0c\u4f60\u8fd8\u6ca1\u6709\u56de\u590d\uff1a\u201c{text}\u201d"}


# 흐리는 표현: 번역하면 '확정'처럼 읽히기 쉬운 말 (시연 화면 강조용. 판정은 LLM·규칙이 한다)
HEDGE = re.compile(r"前向きに検討|検討(?:します|しておきます|させて)|善処します|考えておきます|また今度|機会があれば|行けたら行く"
                   r"|다음에 (?:밥|한번|봐요|보자)|언제 (?:밥|한번)|생각해 ?볼게|검토해 ?볼게|나중에 (?:얘기|보자|봐요)|가능하면|될 수도"
                   r"|circle back|we'?ll see|let me think|maybe (?:later|next time)|i'?ll (?:consider|think about)|if i can"
                   r"|考虑(?:一下|考虑|看看)|研究(?:一下|研究)|再看看|再说吧|看情况|改天|有机会|尽量", re.I)
# 번역 용어집: 대화 문맥으로도 못 고친 오역(뒤풀이 -> ブッフェ)을 고정한다
GLOSSARY = {"ja": {"뒤풀이": "打ち上げ", "회식": "飲み会", "리허설": "リハーサル", "세미나실": "セミナー室", "발표 자료": "発表資料", "회비": "会費"},
            "en": {"뒤풀이": "after-party", "회식": "team dinner", "리허설": "rehearsal", "세미나실": "seminar room", "발표 자료": "presentation slides", "회비": "fee"},
            "zh": {"뒤풀이": "庆功宴", "회식": "聚餐", "리허설": "彩排", "세미나실": "研讨室", "발표 자료": "演示文稿", "회비": "会费"}}


def hedge_phrases(text):
    return [m.group(0) for m in HEDGE.finditer(text)]


# Patterns for status rules R4-R13. Label guide: tie=미결, only uncertain replies=미결, hedge reply=확인 필요, explicit postponement=보류, explicit acceptance=확정
TIE = re.compile(r"(?<![\d:])(\d+)\s*(?:[:\-–対대]|to|vs\.?)\s*\1(?![\d:])|\btied?\b|동률|同数|引き分け|平票|打平", re.I)
UNCERTAIN = re.compile(r"たぶん|多分|かも|\bmaybe\b|\bprobably\b|\bperhaps\b|\bI guess\b|\bidk\b|\bnot sure\b|아마|글쎄|모르겠|也许|大概|可能|不确定|说不准", re.I)
# zh: bare 确定 also means 'are you sure?', so only the settled forms count
CONFIRM_WORD = re.compile(r"확정|confirmed|\bagreed\b|決定|確定|決まり|确定了|定了|就这么定|决定了", re.I)
# zh: 再说吧 after a time word (以后/回头/改天/下次/晚点再说吧) is a postponement, not a hedge
HEDGE_REPLY = re.compile(r"検討(?:します|しておきます|させて)|善処します|考えて(?:おきます|みます)|前向きに考え|行けたら行く|調整してみ"
                         r"|we'?ll see|let me think|i'?ll think about|get back to you|let you know later|hard to say|see how"
                         r"|생각해 ?볼게|검토해 ?볼게|일단\s*보고|상황\s*(?:좀\s*)?보고"
                         r"|考虑(?:一下|考虑|看看|的)|研究(?:一下|研究)|再看看|(?<![后头天次点周月])再说吧|看情况", re.I)
POSTPONE = re.compile(r"circle back|park (?:that|it|this)|put (?:that|it|this) on hold"
                      r"|(?:decide|talk|discuss|revisit|figure out)(?:\s+\w+){0,4}\s+(?:later|tomorrow|next week|next month|on (?:mon|tue|wed|thu|fri|sat|sun)\w*)"
                      r"|나중에\s*(?:정|얘기|다시|결정|논의)|(?:다음에|내일|모레|다음\s*주에?|담주에?|이번\s*주에?|주말에?|추후에?|[월화수목금토일]요일에)\s*다시|일단\s*보류"
                      r"|改めて|後で決め|(?:明日|来週|来月|次回|今度).{0,6}(?:決め|話し|相談|確認)|持ち越し"
                      r"|(?:以后|回头|改天|下次|晚点|明天|后天|下周|下个月|之后|过几天)再(?:说|定|决定|讨论|聊|看)|周[一二三四五六日天]再", re.I)
CONDITIONAL = re.compile(r"가능하면|시간\s*되면|여건\s*되면|상황\s*봐서|될\s*수도|할\s*수\s*있으면"
                         r"|できれば|行けたら|可能なら|都合がつけば|間に合えば|できたら"
                         r"|\bif I can\b|\bif possible\b|\bdepends on\b|\bassuming\b|\bI'?ll try\b|\bhopefully\b"
                         r"|如果可以|如果能|尽量|争取|有空的话|方便的话", re.I)
REFUSAL = re.compile(r"못\s*(?:갈|할|가|하|참석)|어려울\s*것|어렵겠|어려워|힘들\s*것|힘들어|안\s*될\s*것|패스할|취소(?:하|해|됐|되었)"
                     r"|無理|難しい|難しそう|行けない|行けません|できない|できません|厳し(?:い|そう)|キャンセル|参加できな"
                     r"|\bcan'?t\s+(?:make|do|attend|join|go)\b|\bcannot\s+(?:make|do|attend|join|go)\b|\bunable to\b|\bwon'?t be able\b|\bnot available\b|\bhave to pass\b|\bcancel(?:led|ed)?\b"
                     r"|去不了|来不了|做不了|参加不了|没办法|没法|不行|取消|抽不开身", re.I)
SOCIAL = re.compile(r"밥|ご飯|飯|coffee|drinks?\b|lunch|dinner|吃饭|吃个饭|喝咖啡|喝一杯|喝酒", re.I)  # social chit-chat ('let's grab a meal sometime') is not an item
FILLER = re.compile(r"^\s*(?:brb|lol|lmao|haha+|sure,?\s*sometime!?|ㅋ+|ㅎ+|ㅇㅇ|ㄷㄷ|草+|笑+|哈哈+|嗯+)\s*[!?.~]*\s*$", re.I)
# zh: 我来 but not 我来不了 (can't come); 我会 but not 我会考虑 (hedge)
# en: guard I'll / I will against hedged, deferred or negative continuations ('I'll have to get back', 'I'll consider', 'I'll pass')
COMMIT = re.compile(
    r"\b(?:I'?ll|I will)\b(?!\s+(?:not\b|have to\b|probably\b|maybe\b|try\b|see\b|think\b|consider\b|check if\b|get back\b|let you know\b|pass\b|skip\b|decline\b))"
    r"|(?<!생각)(?<!고민)(?<!검토)(?<!고려)(?:할게|하겠습니다)|やります|まとめます|送ります|予約します|確認します|担当します"
    r"|我来(?!不)|我会(?!考虑)|交给我|我负责|没问题",
    re.I,
)

_FINAL_CLAUSE = re.compile(r"^(.+?)(?:은|는|이|가)\s+(.+?)(?:으로|로)\s*(?:확정|결정)(?:되었|됐|했|됨|함)(?:습니다|어요|다|음)?\.?\s*$")
_FINAL_TAIL = re.compile(r"\s*(?:으로|로)?\s*(?:확정|결정)(?:되었|됐|했|됨|함)(?:습니다|어요|다|음)?\.?\s*$")
_CONF_NEED_DECIDE = re.compile(r"(?:을|를)\s*(?:정해야|결정해야|논의해야)\s*(?:합니다|해요|한다|함)\.?\s*$")
_CONF_CHECK_REQ = re.compile(r"(?:을|를)\s*확인(?:해\s*달라는\s*요청|해야\s*(?:합니다|해요|한다|함))(?:입니다|임|해요)?\.?\s*$")
_CONF_REQ_TAIL = re.compile(r"\s*(?:해\s*달라는|하라는)?\s*요청(?:입니다|임|해요)\.?\s*$")
_CONF_Q_TAIL = re.compile(r"\s*(?:할까요|인가요|할\s*것인가|되었는가|됐는가)\??\s*$")


def align_summary(summary, status):
    """상태 배지와 요약 문장의 어긋남을 막는다(예: [미결]인데 '~로 결정되었습니다', [확정]인데 '~정해야 합니다')."""
    s = summary.strip()
    if not s or "“" in s or "「" in s:
        return s
    if status != "확정":
        m = _FINAL_CLAUSE.match(s)
        if m:
            return f"{m.group(1).strip()} ({m.group(2).strip()})"
        s2 = _FINAL_TAIL.sub("", s).strip()
        return s2 or s
    s2 = _CONF_NEED_DECIDE.sub(" 결정", s)
    s2 = _CONF_CHECK_REQ.sub(" 확인", s2)
    s2 = _CONF_REQ_TAIL.sub("", s2)
    s2 = _CONF_Q_TAIL.sub("", s2).strip()
    return s2 or s


def chit(t):
    """Social chit-chat: a hedge plus a meal/coffee word, unless it is an explicit postponement (circle back)."""
    return bool(HEDGE.search(t) and SOCIAL.search(t) and not POSTPONE.search(t))


def _trim_ok(it, orig_ms, rem_ms):
    """근거를 줄인 뒤에도 상태·발화자·핵심 근거어·담당자 불변식이 유지되는지 확인한다."""
    if not rem_ms:
        return False
    if it.status == "확정" and it.type in ("decision", "question") and len({m["user"] for m in rem_ms}) < 2:
        return False
    if it.status == "확정" and any(CONFIRM_WORD.search(m["text"]) for m in orig_ms) and not any(CONFIRM_WORD.search(m["text"]) for m in rem_ms):
        return False
    if it.status == "미결" and any(TIE.search(m["text"]) for m in orig_ms) and not any(TIE.search(m["text"]) for m in rem_ms):
        return False
    if it.status == "보류" and any(POSTPONE.search(m["text"]) for m in orig_ms) and not any(POSTPONE.search(m["text"]) for m in rem_ms):
        return False
    if it.status == "확인 필요" and any(HEDGE_REPLY.search(m["text"]) for m in orig_ms) and not any(HEDGE_REPLY.search(m["text"]) for m in rem_ms):
        return False
    if it.type == "task" and it.owner:
        ol = it.owner.lower()
        if any(m["user"].lower() == ol for m in orig_ms) and not any(m["user"].lower() == ol for m in rem_ms):
            return False
    return True


def card_rules(items, win):
    """Apply the label guide deterministically to LLM items and recover hedge replies and postponements the LLM buried.
    Mutates items in place (may append items) and returns a log."""
    pos = {m["id"]: i for i, m in enumerate(win)}
    by_id = {m["id"]: m for m in win}
    log = []

    def ev_msgs(it):
        return sorted((by_id[e] for e in it.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])

    for n, it in enumerate(items):
        ms0 = ev_msgs(it)
        confirmed_word = any(CONFIRM_WORD.search(m["text"]) for m in ms0)
        hedged = [m["id"] for m in ms0 if HEDGE_REPLY.search(m["text"])]
        # R2b a targeted question cannot be 확정 if none of target_users spoke after the first evidence message
        if it.status == "확정" and it.type == "question" and it.target_users and ms0:
            tl = {t.lower() for t in it.target_users}
            if not any(m["user"].lower() in tl for m in ms0[1:]):
                log.append(f"R2b item{n}: 질문 대상({it.target_users})의 답이 없음 -> 미결")
                it.status = "미결"
        # R6b a 확정 item whose evidence holds a hedge reply and no explicit confirm word -> 확인 필요
        if it.status == "확정" and hedged and not confirmed_word:
            log.append(f"R6 item{n}: 확정 근거에 완곡한 답 -> 확인 필요")
            it.status = "확인 필요"
        # R9 drop chit-chat and pure phatic filler from any evidence, and hedge replies from explicitly confirmed items
        drop = {m["id"] for m in ms0 if chit(m["text"]) or FILLER.match(m["text"])}
        if it.status == "확정":
            drop |= set(hedged)
        rem_ms = [m for m in ms0 if m["id"] not in drop]
        if drop and _trim_ok(it, ms0, rem_ms):
            log.append(f"R9 item{n}: 근거에서 {sorted(drop)} 뺌")
            it.evidence_ids = [e for e in it.evidence_ids if e not in drop]
        ms = ev_msgs(it)
        if not ms:
            continue
        # R4 tie without an explicit confirm word -> 미결 (not 보류/확정)
        if it.status in ("보류", "확정") and not confirmed_word and any(TIE.search(m["text"]) for m in ms):
            log.append(f"R4 item{n}: 동률 표현 -> {it.status} -> 미결")
            it.status = "미결"
        # R5 only uncertain replies ('maybe', 'idk', '아마', '不确定') and no explicit confirm word/solid commit -> 미결
        elif it.status == "확정" and not confirmed_word and any(UNCERTAIN.search(m["text"]) for m in ms[1:]):
            has_solid = any(COMMIT.search(m["text"]) and not UNCERTAIN.search(m["text"]) and not HEDGE_REPLY.search(m["text"]) for m in ms[1:])
            if it.type != "task" or not has_solid:
                log.append(f"R5 item{n}: 불확실한 반응뿐 -> 미결")
                it.status = "미결"
        # R2c decision consensus guard: proposal + single light reaction (2 speakers, 2 msgs) or question-ending reply without CONFIRM_WORD -> 미결
        if it.type == "decision" and it.status == "확정" and not confirmed_word:
            who = {m["user"] for m in ms}
            last_txt = ms[-1]["text"]
            if (len(who) == 2 and len(ms) == 2 and ASKING.search(ms[0]["text"])) or (len(ms) >= 2 and ("?" in last_txt or "？" in last_txt)):
                log.append(f"R2c item{n}: 결정에 명시적 2인 이상 동의 부족(단독 호응/반문) -> 미결")
                it.status = "미결"
        # R7b wide-item tail postponement: explicit postponement in last 2 messages without confirm/tie -> 보류
        if it.status in ("미결", "확정") and len(ms) >= 4 and not confirmed_word and not any(TIE.search(m["text"]) for m in ms):
            if any(POSTPONE.search(m["text"]) for m in ms[-2:]):
                log.append(f"R7 item{n}: 후반 연기 표현 -> {it.status} -> 보류")
                it.status = "보류"
        # R11 conditional/tentative reply without explicit confirm/solid commit -> 미결
        if it.status == "확정" and not confirmed_word:
            replies = ms[1:] if len(ms) >= 2 else ms
            has_cond = any(CONDITIONAL.search(m["text"]) for m in replies)
            has_solid = any(COMMIT.search(m["text"]) and not CONDITIONAL.search(m["text"]) and not HEDGE.search(m["text"]) and not UNCERTAIN.search(m["text"]) for m in replies)
            if has_cond and not has_solid:
                log.append(f"R11 item{n}: 조건부·잠정 표현 -> 미결")
                it.status = "미결"
        # R12 refusal/unable/cancellation in tail or by task owner without explicit confirm -> 미결
        if it.status == "확정" and not confirmed_word:
            owner_ref = bool(it.type == "task" and it.owner and any(m["user"].lower() == it.owner.lower() and REFUSAL.search(m["text"]) and not COMMIT.search(m["text"]) for m in ms))
            tail_ref = bool(len(ms) >= 2 and REFUSAL.search(ms[-1]["text"]) and not COMMIT.search(ms[-1]["text"]))
            if owner_ref or tail_ref:
                log.append(f"R12 item{n}: 거절·불가 표현 -> 미결")
                it.status = "미결"
        # R13 reply_to target recovery for question items with empty target_users
        if it.type == "question" and not it.target_users:
            rt = ms[0].get("reply_to")
            if rt in by_id and by_id[rt]["user"] != ms[0]["user"]:
                it.target_users = [by_id[rt]["user"]]
                log.append(f"R13 item{n}: reply_to 대상 복구 -> {it.target_users}")
        # R8 the person asked explicitly accepts -> task 확정 (never override '확인 필요' or accept hedged/uncertain/postponed/conditional/refusal replies)
        if it.status not in ("확정", "확인 필요") and it.type in ("question", "task"):
            asker = ms[0]["user"]
            expected = {u.lower() for u in it.target_users if u} | ({it.owner.lower()} if it.owner else set())
            expected.discard(asker.lower())
            ok = next((m for m in ms[1:] if m["user"] != asker and (not expected or m["user"].lower() in expected)
                       and COMMIT.search(m["text"])
                       and not (HEDGE.search(m["text"]) or HEDGE_REPLY.search(m["text"]) or UNCERTAIN.search(m["text"]) or POSTPONE.search(m["text"]) or CONDITIONAL.search(m["text"]) or REFUSAL.search(m["text"]))), None)
            if ok is not None:
                log.append(f"R8 item{n}: {ok['user']}의 수락 -> task 확정")
                it.type, it.status, it.owner = "task", "확정", ok["user"]

    for i, m in enumerate(win):
        if chit(m["text"]):
            continue
        covered = [it for it in items if m["id"] in it.evidence_ids and len(it.evidence_ids) <= 3]
        # R6 hedge reply: narrow items covering it go 확정/미결 -> 확인 필요; if none covers it, add a 확인 필요 item
        if HEDGE_REPLY.search(m["text"]):
            for it in covered:
                if it.status in ("확정", "미결"):
                    log.append(f"R6 {it.summary[:20]!r}: 완곡한 답 -> 확인 필요")
                    it.status = "확인 필요"
            if not covered:
                rt = m.get("reply_to")
                if rt in by_id:
                    prev = by_id[rt]
                    asked = prev["user"] != m["user"] and bool(ASKING.search(prev["text"]))
                else:
                    prev = win[i - 1] if i else None
                    asked = prev is not None and m["user"].lower() in prev["text"].lower() and bool(ASKING.search(prev["text"]))
                items.append(Item(type="task" if asked else "decision", summary=f"{m['user']}의 완곡한 답: “{m['text'][:50]}”", status="확인 필요",
                                  owner=m["user"] if asked else None, target_users=[],
                                  evidence_ids=[prev["id"], m["id"]] if asked else [m["id"]], confidence=1.0))
                log.append(f"R6 #{m['id']}: 완곡한 답을 '확인 필요' 항목으로 추가")
        # R7 explicit postponement: narrow items covering it go 미결/확정 -> 보류 (unless tie/confirmed); if none covers it, add a 보류 item
        elif POSTPONE.search(m["text"]) and not TIE.search(m["text"]):
            for it in covered:
                ems = ev_msgs(it)
                if it.status in ("미결", "확정") and not any(CONFIRM_WORD.search(x["text"]) or TIE.search(x["text"]) for x in ems):
                    log.append(f"R7 {it.summary[:20]!r}: 연기 표현 -> {it.status} -> 보류")
                    it.status = "보류"
            if not covered:
                items.append(Item(type="decision", summary=f"{m['user']}이(가) 미룬 일: “{m['text'][:50]}”", status="보류", owner=None, target_users=[],
                                  evidence_ids=[m["id"]], confidence=1.0))
                log.append(f"R7 #{m['id']}: 연기 표현을 '보류' 항목으로 추가")

    # R10 근거 범위 좁히기: 넓은 항목(>=4)이 다른 좁은 항목·뒤 주제의 메시지까지 끌어온 경우를 정리한다
    for n, it in enumerate(items):
        if len(it.evidence_ids) < 4:
            continue
        ms = ev_msgs(it)
        if len(ms) < 4:
            continue
        # R10a 다른 좁은 항목(<=3)이 가진 근거를 넓은 항목에서 뺌 (첫 발화와 핵심 근거 불변식은 유지, 항목별로 검사)
        dropped_a = []
        for j, ot in enumerate(items):
            if j == n or not (1 <= len(ot.evidence_ids) <= 3) or len(ot.evidence_ids) >= len(ms) or set(ot.evidence_ids) == set(it.evidence_ids):
                continue
            ot_ids = set(ot.evidence_ids)
            rem = [m for m in ms if m["id"] == ms[0]["id"] or m["id"] not in ot_ids]
            if len(rem) < len(ms) and _trim_ok(it, ms, rem):
                dropped_a.extend(sorted({m["id"] for m in ms} - {m["id"] for m in rem}))
                ms = rem
        if dropped_a:
            log.append(f"R10a item{n}: 다른 항목 근거 {sorted(set(dropped_a))} 뺌")
            it.evidence_ids = [m["id"] for m in ms]
        # R10b 시간 간격(>=4) 뒤로 튄 근거가 이미 앞부분에서 확정됐거나 전부 다른 항목에 속하면 자름
        if len(ms) >= 4:
            other_all = {e for j, ot in enumerate(items) if j != n for e in ot.evidence_ids}
            gap_at = next((k for k in range(1, len(ms)) if pos[ms[k]["id"]] - pos[ms[k - 1]["id"]] >= 4), None)
            if gap_at is not None:
                prefix, suffix = ms[:gap_at], ms[gap_at:]
                settled = it.status == "확정" and (
                    any(CONFIRM_WORD.search(m["text"]) for m in prefix)
                    or (it.type == "task" and it.owner and any(m["user"].lower() == it.owner.lower() and COMMIT.search(m["text"]) for m in prefix)))
                if (settled or all(m["id"] in other_all for m in suffix)) and _trim_ok(it, ms, prefix):
                    log.append(f"R10b item{n}: 간격 뒤 근거 {[m['id'] for m in suffix]} 뺌")
                    it.evidence_ids = [m["id"] for m in prefix]
                    ms = prefix
        # R10c 확정 task가 담당자 수락 뒤에 다른 항목 메시지를 끌고 오면 수락 뒤에서 자름
        if len(ms) >= 4 and it.type == "task" and it.status == "확정" and it.owner:
            ol = it.owner.lower()
            other_all = {e for j, ot in enumerate(items) if j != n for e in ot.evidence_ids}
            k = next((i for i, m in enumerate(ms) if m["user"].lower() == ol and COMMIT.search(m["text"])), None)
            if k is None and ms[0]["user"].lower() == ol:
                k = 0
            if k is not None:
                cut = next((i for i in range(k + 1, len(ms)) if ms[i]["id"] in other_all and ms[i]["user"].lower() != ol), None)
                if cut is not None and _trim_ok(it, ms, ms[:cut]):
                    log.append(f"R10c item{n}: 수락 뒤 다른 항목 근거 {[m['id'] for m in ms[cut:]]} 뺌")
                    it.evidence_ids = [m["id"] for m in ms[:cut]]
    return log


def detect_lang(text):
    """한글·가나(한자 포함)·라틴 글자 수로 ko/ja/en 추정. 판단할 글자가 없으면 None."""
    h, k, c, l = len(HANGUL.findall(text)), len(KANA.findall(text)), len(KANJI.findall(text)), len(LATIN.findall(text))
    if h + k + c + l == 0:
        return None
    # ponytail: Han without any kana counts as Chinese, so a kanji-only Japanese line ('了解') reads as zh;
    # participants() takes each person's majority language, which absorbs the odd line
    han = (k + c, "ja") if k else (c, "zh")
    return max((h, "ko"), han, (l * 0.5, "en"))[1]


def load_rows(db, group_id):
    con = sqlite3.connect(db)
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(messages)").fetchall()}
        if {"message_id", "quoted_message_id"} <= cols:
            return con.execute(
                "SELECT rowid, user_id, text, ts, message_id, quoted_message_id FROM messages WHERE group_id=? ORDER BY ts, rowid",
                (group_id,),
            ).fetchall()
        return con.execute("SELECT rowid, user_id, text, ts FROM messages WHERE group_id=? ORDER BY ts, rowid", (group_id,)).fetchall()
    finally:
        con.close()


def groups_for_user(db, user_id):
    con = sqlite3.connect(db)
    try:
        return [g for g, _ in con.execute(
            "SELECT group_id, MAX(ts) FROM messages WHERE user_id=? AND group_id IS NOT NULL GROUP BY group_id ORDER BY 2 DESC", (user_id,))]
    finally:
        con.close()


def build_messages(rows, names, prefix_mode=False):
    mid_to_id = {}
    for row in rows:
        if len(row) >= 5 and row[4]:
            mid_to_id[row[4]] = row[0]
    out = []
    for row in rows:
        rowid, uid, text, ts = row[:4]
        qmid = row[5] if len(row) >= 6 else None
        name = names.get(uid) or (f"참여자-{uid[-4:]}" if uid else "알 수 없음")
        body = text
        if prefix_mode:
            m = SPEAKER.match(text)
            if m and not m.group(2).startswith("//"):  # https://... 같은 주소는 발화자 표기가 아님
                name, body = m.group(1), m.group(2).strip()
        msg = {"id": rowid, "user": name, "user_id": uid, "text": body, "ts": ts, "lang": detect_lang(body)}
        if qmid and qmid in mid_to_id:
            msg["reply_to"] = mid_to_id[qmid]
        out.append(msg)
    return out


def participants(msgs):
    langs = {}
    for m in msgs:
        if m["lang"]:
            langs.setdefault(m["user"], Counter())[m["lang"]] += 1
        else:
            langs.setdefault(m["user"], Counter())
    return {u: (c.most_common(1)[0][0] if c else "ko") for u, c in langs.items()}


def select_window(msgs, viewer, last_opened_ts=None, mode="away"):
    """반환: (메시지 목록, 기준) 기준은 last_opened / last_spoke / recent"""
    if mode == "away":
        if last_opened_ts:
            since, basis = last_opened_ts, "last_opened"
        else:
            own = [m["ts"] for m in msgs if m["user"] == viewer]
            since, basis = (max(own), "last_spoke") if own else (None, "recent")
        win = [m for m in msgs if since is not None and m["ts"] > since]
        if len(win) >= 3:
            return win[-MAX_MESSAGES:], basis
    return msgs[-RECENT:], "recent"


def _merge_status(s1, s2):
    """같은 주제·요약의 인접 중복 항목을 합칠 때 상태를 결정한다(단독으로 확정으로 올리지 않음)."""
    if s1 == s2:
        return s1
    if {s1, s2} == {"미결", "보류"}:
        return "보류"
    order = ("확인 필요", "미결", "보류", "확정")
    return min((s1, s2), key=lambda s: order.index(s) if s in order else 99)


def _merge_adjacent_same_summary(items, win):
    pos = {m["id"]: i for i, m in enumerate(win)}
    merged = []
    for it in items:
        key = (it.type, re.sub(r"[\s.?!·,]+", "", it.summary).lower())
        cur_pos = [pos[e] for e in it.evidence_ids if e in pos]
        hit = None
        if len(key[1]) >= 3 and cur_pos:
            for prev in merged:
                pkey = (prev.type, re.sub(r"[\s.?!·,]+", "", prev.summary).lower())
                ppos = [pos[e] for e in prev.evidence_ids if e in pos]
                if pkey == key and ppos:
                    gap = max(min(cur_pos) - max(ppos), min(ppos) - max(cur_pos))
                    if gap <= 1:
                        hit = prev
                        break
        if hit is not None:
            hit.status = _merge_status(hit.status, it.status)
            hit.evidence_ids = sorted(set(hit.evidence_ids) | set(it.evidence_ids), key=lambda e: pos.get(e, e))
            if not hit.owner and it.owner:
                hit.owner = it.owner
            for t in it.target_users:
                if t not in hit.target_users:
                    hit.target_users.append(t)
        else:
            merged.append(it)
    return merged


def dedup_and_align(items, win):
    """중복 항목 정리, 인접 동일 요약 병합, 상태-문장 어긋남 교정."""
    seen, uniq = set(), []
    for it in items:  # 같은 항목 중복 제거
        key = (it.type, it.status, tuple(sorted(it.evidence_ids)), it.summary.strip())
        if key not in seen and (it.type, tuple(sorted(it.evidence_ids))) not in {(k[0], k[2]) for k in seen if k[2]}:
            seen.add(key)
            uniq.append(it)
    uniq = _merge_adjacent_same_summary(uniq, win)
    decided = {(it.status, tuple(sorted(it.evidence_ids))) for it in uniq if it.type == "decision" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.type == "task" and (it.status, tuple(sorted(it.evidence_ids))) in decided)]  # 같은 근거의 결정과 할 일이 겹치면 결정만 남김
    non_q_conf = {tuple(sorted(it.evidence_ids)) for it in uniq if it.status == "확정" and it.type != "question" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.status == "확정" and it.type == "question" and tuple(sorted(it.evidence_ids)) in non_q_conf)]
    by_id = {m["id"]: m for m in win}
    confirmed_word_ids = {e for it in uniq if it.status == "확정" for e in it.evidence_ids
                          if e in by_id and CONFIRM_WORD.search(by_id[e]["text"])}
    uniq = [it for it in uniq if not (len(it.evidence_ids) == 1 and it.status == "미결"
                                      and not it.target_users and it.evidence_ids[0] in confirmed_word_ids)]
    for it in uniq:
        it.summary = align_summary(it.summary, it.status)
    return uniq


def extract(win, parts, seed=0, temperature=0, raw_out=None):
    """raw_out: 리스트를 주면 모델 원문 응답을 담아 준다(평가 기록용). seed·temperature 기본값은 카드와 같다(0, 0)."""
    conv = {"participants": parts, "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
    t = time.time()
    raw, _, _ = call_ollama(MODEL, SYSTEM_V3, build_prompt(conv), HOST, seed, Result3, temperature)
    if raw_out is not None:
        raw_out.append(raw)
    items = [Item(**it.model_dump()) for it in Result3.model_validate_json(raw).items]
    ids = {m["id"] for m in win}
    for it in items:  # 대화에 없는 메시지 id를 근거로 대면 버린다
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    rules_log = apply_rules(items, conv)  # R1 근거 없는 확정, R2 발화자 1명뿐인 결정·질문의 확정 -> 미결, R3 호칭·음차 정규화
    rules_log += card_rules(items, win)  # R2b/R2c, R4-R13: label guide + 근거 범위 좁히기
    uniq = dedup_and_align(items, win)
    return uniq, round(time.time() - t, 1), rules_log


def unanswered_to(win, viewer, lang):
    """규칙: 다른 사람의 메시지에 내 이름이 있거나 내 메시지에 답장(reply_to)하면서 질문·요청 표현이 있는데,
    내가 답장(reply_to)하거나 바로 뒤 3개 메시지 안에 말하지 않았으면 '답하지 않은 질문'."""
    v = viewer.lower()
    by_id = {m["id"]: m for m in win}

    def directed_to_me(m):
        if m["user"] == viewer or not ASKING.search(m["text"]):
            return False
        if v in m["text"].lower():
            return True
        rt = m.get("reply_to")
        return rt in by_id and by_id[rt]["user"] == viewer

    out = []
    for i, m in enumerate(win):
        if not directed_to_me(m):
            continue
        # 명시적 답장(reply_to == m['id'])은 거리와 상관없이 답한 것으로 본다
        if any(x["user"] == viewer and x.get("reply_to") == m["id"] for x in win[i + 1:]):
            continue
        # 일반 답장은 뒤 3개 메시지 안에서 다른 메시지에 대한 답장(reply_to != m['id'])이 아닐 때만 인정
        reply = next((j for j in range(i + 1, min(i + 4, len(win)))
                      if win[j]["user"] == viewer and win[j].get("reply_to") in (None, m["id"])), None)
        # if another question to me came before my reply, the reply answers that later question
        if reply is not None and not any(directed_to_me(x) for x in win[i + 1:reply]):
            continue
        text = m["text"] if len(m["text"]) <= 60 else m["text"][:57] + "..."
        out.append({"type": "question", "status": "open", "source": "rule", "owner": None, "targets": [viewer],
                    "evidence": [m["id"]], "text": UNANSWERED.get(lang, UNANSWERED["en"]).format(who=m["user"], text=text)})
    return out


def personalize(items, viewer, rule_items=(), authors=None):
    """authors: 메시지 id -> (발화자, 내용). 첫 근거 메시지가 내 질문·요청이면 '내가 요청한 것'으로 분류한다."""
    v = viewer.lower()
    authors = authors or {}
    buckets = {k: [] for k in ("to_me", "my_tasks", "my_asks", "open", "decided", "hold")}
    ruled = {e for r in rule_items for e in r["evidence"]}
    rule_targets = {}
    for r in rule_items:
        for e in r["evidence"]:
            rule_targets.setdefault(e, set()).update(t.lower() for t in r.get("targets", []))
    buckets["to_me"].extend(rule_items)
    for it in items:
        ev = list(it.evidence_ids)
        is_ruled_q = (it.type == "question" and ev and min(ev) in rule_targets
                      and (not it.target_users or any(t.lower() in rule_targets[min(ev)] for t in it.target_users)))
        if (ev and set(ev) <= ruled) or is_ruled_q:  # 규칙이 이미 잡은 질문은 LLM 쪽을 버림
            continue
        if len(ev) >= 4 and ruled & set(ev):
            rem = [e for e in ev if e == min(ev) or e not in ruled]
            if rem and (not authors or not (it.status == "확정" and it.type in ("decision", "question")
                                            and len({authors[e][0] for e in rem if e in authors}) < 2)):
                ev = rem
        targets = [t.lower() for t in it.target_users]
        owner = (it.owner or "").lower()
        row = {"type": it.type, "status": STATUS_KEY.get(it.status, "open"), "text": it.summary, "source": "llm",
               "owner": it.owner, "targets": it.target_users, "evidence": ev}
        first = authors.get(min(ev)) if ev else None  # (발화자, 내용)
        if it.status != "확정" and owner != v and first and first[0].lower() == v and ASKING.search(first[1]):
            buckets["my_asks"].append(row)
        elif v in targets and owner != v:
            buckets["to_me"].append(row)
        elif it.type == "task" and owner == v:
            buckets["my_tasks"].append(row)
        elif it.status == "확정":
            buckets["decided"].append(row)
        elif it.status == "보류":
            buckets["hold"].append(row)
        else:
            buckets["open"].append(row)
    for k in ("open", "to_me", "my_asks"):  # '확인 필요'를 위로
        buckets[k].sort(key=lambda r: r["status"] != "check")
    return [{"key": k, "items": rows} for k, rows in buckets.items() if rows]


def protect_names(texts, names):
    """이름을 번역 전에 자리표시자로 바꾼다 (모델이 민수 -> 民秀처럼 바꾸는 것을 막음)."""
    order = sorted({x for x in names if x}, key=len, reverse=True)
    out = []
    for t in texts:
        for i, name in enumerate(order):
            t = t.replace(name, f"<{i}>")
        out.append(t)
    return out, order


def restore_names(texts, order):
    out = []
    for t in texts:
        for i, name in enumerate(order):
            t = re.sub(rf"\s?[<＜]\s?{i}\s?[>＞]\s?", lambda m: (" " if m.group(0).startswith(" ") else "") + name + (" " if m.group(0).endswith(" ") else ""), t)
        out.append(t)
    return out


_KEY_TO_KO = {"confirmed": "확정", "open": "미결", "hold": "보류", "check": "확인 필요"}


def translate(texts, lang, names=(), context=(), statuses=None):
    """한국어 요약문을 보는 사람 언어로. 이름은 그대로 지키고 상태(확정/미결/보류/확인 필요)가 뒤집히지 않게 번역한다."""
    if lang not in LANG_NAME or not texts:
        return texts, None
    n = len(texts)
    src, order = protect_names(texts, names)
    system = (f"너는 번역기다. 주어진 한국어 문장 목록을 {LANG_NAME[lang]}로 번역한다. <0>, <1> 같은 표시는 사람 이름이니 그대로 둔다. 숫자, 금액과 통화 단위(원, ウォン, won, 韩元)는 원문 그대로 둔다. "
              "확정·보류·미결·확인 필요 같은 상태를 바꾸지 마라. 확정된 내용을 추측이나 완곡한 표현으로 바꾸지 마라. 같은 개수, 같은 순서로 번역문만 넣는다."
              " 다음 단어는 반드시 이렇게 번역한다: " + ", ".join(f"{k} -> {v}" for k, v in GLOSSARY[lang].items()) + ".")
    if statuses is not None:
        ko_st = [_KEY_TO_KO.get(s, s) for s in statuses]
        system += (" 각 항목의 status를 반드시 반영한다. status가 '미결'·'확인 필요'·'보류'인 항목은 절대 완료된 과거형"
                   "(예: sent, secured, booked, decided, completed, 完了, 済み, 已完成, 已确定)으로 번역하지 말고, "
                   "명사구나 미완료·요청·논의 표현(예: 'Slide template request', 'Securing projector cable', 'テンプレート送信依頼')으로 번역한다. "
                   "status가 '확정'인 항목만 확정·완료 표현을 쓸 수 있다. 출력에는 status 단어를 붙이지 말고 번역문만 넣는다.")
        payload = [{"status": s, "text": t} for s, t in zip(ko_st, src)]
    else:
        payload = src
    if context:  # 대화에 실제로 나온 그 언어 문장을 용어집처럼 준다 (뒤풀이 -> 打ち上げ)
        system += (" 아래는 이 대화에서 실제로 쓰인 " + LANG_NAME[lang] + " 문장들이다. 번역할 때 먼저 이 문장들에서 같은 뜻의 단어를 찾아 그대로 쓴다 "
                   "(한국어 단어를 그대로 남기지 말고 반드시 " + LANG_NAME[lang] + "로 쓴다). 참고 문장 자체는 출력하지 마라.\n참고 문장: " + json.dumps(list(context)[-20:], ensure_ascii=False))
    schema = {"type": "object", "properties": {"translations": {"type": "array", "items": {"type": "string"}, "minItems": n, "maxItems": n}},
              "required": ["translations"]}
    body = {"model": MODEL, "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            "format": schema, "stream": False, "keep_alive": poc2_v2.KEEP_ALIVE,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2048}}
    if MODEL not in poc2_v2._NO_THINK_MODELS:
        body["think"] = False
    t, err = time.time(), None
    for _ in range(3):  # Ollama 실행기 오류·개수 불일치 시 최대 3회 시도
        try:
            r = requests.post(f"{HOST}/api/chat", json=body, timeout=max(120, poc2_v2.TIMEOUT))
            if r.status_code == 400 and "think" in body and "think" in (getattr(r, "text", "") or "").lower():
                poc2_v2._NO_THINK_MODELS.add(MODEL)
                body.pop("think", None)
                r = requests.post(f"{HOST}/api/chat", json=body, timeout=max(120, poc2_v2.TIMEOUT))
            r.raise_for_status()
            out = json.loads(r.json()["message"]["content"])["translations"]
            if len(out) != n:
                raise ValueError(f"count mismatch ({len(out)} != {n})")
            return restore_names(out, order), round(time.time() - t, 1)
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3)
    return texts, f"번역 실패: {err}"


_EXTRACT_CACHE = {}
_TRANSLATE_CACHE = {}


def cached_extract(win, parts):
    """같은 구간·참여자면 추출을 다시 하지 않는다 (사람마다 카드를 만들 때 LLM 추출은 한 번, 번역만 사람별)."""
    key = json.dumps([[(m["id"], m["user"], m["text"], m.get("reply_to")) for m in win], parts, MODEL], ensure_ascii=False, sort_keys=True)
    if key not in _EXTRACT_CACHE:
        if len(_EXTRACT_CACHE) > 64:  # ponytail: 통째로 비움. 시연·PoC 규모에서는 충분
            _EXTRACT_CACHE.clear()
        _EXTRACT_CACHE[key] = extract(win, parts)
    return copy.deepcopy(_EXTRACT_CACHE[key])


def cached_translate(texts, lang, names=(), context=(), statuses=None):
    """같은 언어·문맥·상태의 항목 번역은 재사용한다(같은 방의 동일 언어 참여자 간 문구 일관성 + 속도 향상)."""
    if lang not in LANG_NAME or not texts:
        return texts, None
    st_list = list(statuses) if statuses is not None else [None] * len(texts)
    base_key = (lang, tuple(sorted({x for x in names if x})), tuple(list(context)[-20:]), MODEL)
    out = [None] * len(texts)
    miss_idx, miss_texts, miss_st = [], [], []
    for i, (txt, st) in enumerate(zip(texts, st_list)):
        k = (base_key, txt, st)
        if k in _TRANSLATE_CACHE:
            out[i] = _TRANSLATE_CACHE[k]
        else:
            miss_idx.append(i)
            miss_texts.append(txt)
            miss_st.append(st)
    if not miss_idx:
        return out, 0.0
    tr_miss, sec_or_err = translate(miss_texts, lang, names, context, statuses=miss_st if statuses is not None else None)
    if isinstance(sec_or_err, str):
        for i, txt in zip(miss_idx, tr_miss):
            out[i] = txt
        return out, sec_or_err
    if len(_TRANSLATE_CACHE) > 512:
        _TRANSLATE_CACHE.clear()
    for i, src_txt, st, dst_txt in zip(miss_idx, miss_texts, miss_st, tr_miss):
        out[i] = dst_txt
        _TRANSLATE_CACHE[(base_key, src_txt, st)] = dst_txt
    return out, sec_or_err


def make_card(db, group_id, viewer, names, lang=None, last_opened_ts=None, mode="away", prefix_mode=False):
    msgs = build_messages(load_rows(db, group_id), names, prefix_mode)
    parts = participants(msgs)
    if lang is None:
        lang = parts.get(viewer, "ko")
    win, basis = select_window(msgs, viewer, last_opened_ts, mode)
    win_parts = {u: l for u, l in parts.items() if u in {m["user"] for m in win} or u == viewer}
    items, t_extract, rules_log = cached_extract(win, win_parts)
    rule_items = unanswered_to(win, viewer, lang)
    sections = personalize(items, viewer, rule_items, {m["id"]: (m["user"], m["text"]) for m in win})
    flat = [it for s in sections for it in s["items"] if it.get("source") == "llm"]  # 규칙 항목은 이미 보는 사람 언어
    ctx = [m["text"] for m in win if m["lang"] == lang]
    tr, t_translate = cached_translate([it["text"] for it in flat], lang, list(parts), ctx, statuses=[it["status"] for it in flat])
    for it, text in zip(flat, tr):
        it["text"] = text
    used = {e for s in sections for it in s["items"] for e in it["evidence"]}
    return {"viewer": viewer, "lang": lang, "basis": basis, "mode": mode, "prefix_mode": prefix_mode,
            "window": {"count": len(win), "from_ts": win[0]["ts"] if win else None, "to_ts": win[-1]["ts"] if win else None},
            "total_messages": len(msgs), "participants": parts, "sections": sections,
            "messages": {m["id"]: {"user": m["user"], "lang": m["lang"], "text": m["text"]} for m in win if m["id"] in used},
            "rules_log": rules_log, "rule_items": len(rule_items), "items_ko": [it.model_dump() for it in items],
            "model": MODEL, "seconds": {"extract": t_extract, "translate": t_translate if isinstance(t_translate, float) else None},
            "warning": t_translate if isinstance(t_translate, str) else None, "created_at": time.time()}