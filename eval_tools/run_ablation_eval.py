"""규칙 절제(Ablation) 및 실험적 요소 비교 하네스.

1) 규칙 절제 (--mode rules):
   같은 LLM 원문 응답 1회를 캐시해두고 아래 조건들을 짝지어 채점한다(LLM 변동 0):
   - raw_llm       : 규칙 없음 (LLM 원문만)
   - r1_r3         : core.rules 기본 규칙만 (R1~R3)
   - current       : 현재 파이프라인 (R1~R10 + 미답 질문 규칙)
   - no_r6b        : current에서 R6b(넓은 항목 완곡 강등)만 제거 (IMPROVEMENT_LOG 재검증)
   - no_r10        : current에서 R10(근거 좁히기)만 제거
   - plus_r11      : current + R11(조건부·잠정 표현 확정 강등)
   - plus_r12      : current + R12(거절·불가·취소 표현 확정 강등)
   - plus_r13      : current + R13(reply_to 기반 대상 복구·근거 보호)
   - plus_r14      : current + R14(수락 없는 1인 요청 task 확정 강등)
   - plus_all      : current + R11~R14 모두 적용

2) 실험적 요소 비교 (--mode experiments):
   - E0_v3_base        : 현재 SYSTEM_V3 + 규칙
   - E1_prompt_v4      : 4언어(한·일·영·중) 확장 + 판정 경계 보강 프롬프트(SYSTEM_V4)
   - E2_critic_verify  : 2단계 확정 검증기(CONFIRM_WORD 없는 '확정' 항목만 경량 Critic 1회 검증)
   - E3_adaptive_topic : 붕괴 감지형 적응 주제 분할(segment 후 붕괴 시 전체 추출 폴백)
   - E4_think_on       : thinking 모드 활성화 (qwen3 등 지원 모델)

실행 예 (저장소 폴더에서):
  python -X utf8 eval_tools/run_ablation_eval.py --mode rules --stratified 24 --seeds 1 --out eval_runs/ablation_rules
  python -X utf8 eval_tools/run_ablation_eval.py --mode experiments --stratified 24 --seeds 1 --out eval_runs/ablation_exp
"""
import argparse
import copy
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime
from types import SimpleNamespace
from typing import List, Literal

from pydantic import BaseModel, ValidationError

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402
from core import rules as R  # noqa: E402
from core.extractor import Item, build_prompt  # noqa: E402
from eval_tools import run_eval as RE  # noqa: E402
from eval_tools import run_model_eval as RME  # noqa: E402
from eval_tools import run_topic_eval as RTE  # noqa: E402
from eval_tools.common import load, save  # noqa: E402

# ---- 신규 후보 규칙 정규식 (R11~R15, 개발 세트 오류 분석 기반 일반화) ----
TIE_EXT = re.compile(
    r"(?<![\d:])(\d+)\s*(?:[:\-–対대]|to|vs\.?)\s*\1(?![\d:])|\btied?\b|동률|同数|引き分け|平票|打平",
    re.I,
)
UNCERTAIN_EXT = re.compile(
    r"たぶん|多分|かも|\bmaybe\b|\bprobably\b|\bperhaps\b|\bI guess\b|\bidk\b|\bnot sure\b|아마|글쎄|모르겠|也许|大概|可能|不确定|说不准",
    re.I,
)
HEDGE_REPLY_EXT = re.compile(
    r"検討(?:します|しておきます|させて)|善処します|考えて(?:おきます|みます)|前向きに考え|行けたら行く|調整してみ"
    r"|we'?ll see|let me think|i'?ll think about|get back to you|let you know later|hard to say|see how"
    r"|생각해 ?볼게|검토해 ?볼게|일단\s*보고|상황\s*(?:좀\s*)?보고"
    r"|考虑(?:一下|考虑|看看|的)|研究(?:一下|研究)|再看看|(?<![后头天次点周月])再说吧|看情况",
    re.I,
)
POSTPONE_EXT = re.compile(
    r"circle back|park (?:that|it|this)|put (?:that|it|this) on hold"
    r"|(?:decide|talk|discuss|revisit|figure out)(?:\s+\w+){0,4}\s+(?:later|tomorrow|next week|next month|on (?:mon|tue|wed|thu|fri|sat|sun)\w*)"
    r"|나중에\s*(?:정|얘기|다시|결정|논의)|(?:다음에|내일|모레|다음\s*주에?|담주에?|이번\s*주에?|주말에?|추후에?|[월화수목금토일]요일에)\s*다시|일단\s*보류"
    r"|改めて|後で決め|(?:明日|来週|来月|次回|今度).{0,6}(?:決め|話し|相談|確認)|持ち越し"
    r"|(?:以后|回头|改天|下次|晚点|明天|后天|下周|下个月|之后|过几天)再(?:说|定|决定|讨论|聊|看)|周[一二三四五六日天]再",
    re.I,
)
CONDITIONAL = re.compile(
    r"가능하면|시간\s*되면|여건\s*되면|상황\s*봐서|될\s*수도|할\s*수\s*있으면"
    r"|できれば|行けたら|可能なら|都合がつけば|間に合えば|できたら"
    r"|\bif I can\b|\bif possible\b|\bdepends on\b|\bassuming\b|\bI'?ll try\b|\bhopefully\b"
    r"|如果可以|如果能|尽量|争取|有空的话|方便的话",
    re.I,
)
REFUSAL = re.compile(
    r"못\s*(?:갈|할|가|하|참석)|어려울\s*것|어렵겠|어려워|힘들\s*것|힘들어|안\s*될\s*것|패스할|취소(?:하|해|됐|되었)"
    r"|無理|難しい|難しそう|行けない|行けません|できない|できません|厳し(?:い|そう)|キャンセル|参加できな"
    r"|\bcan'?t\s+(?:make|do|attend|join|go)\b|\bcannot\s+(?:make|do|attend|join|go)\b|\bunable to\b|\bwon'?t be able\b|\bnot available\b|\bhave to pass\b|\bcancel(?:led|ed)?\b"
    r"|去不了|来不了|做不了|参加不了|没办法|没法|不行|取消|抽不开身",
    re.I,
)

# ---- 실험 1: 4언어 확장 + 판정 경계 보강 프롬프트 (SYSTEM_V4) ----
SYSTEM_V4 = """너는 다국어(한국어·일본어·영어·중국어) 그룹 채팅에서 '질문 / 할 일 / 결정' 항목을 뽑는 추출기다.
요약문을 쓰지 말고, 반드시 주어진 JSON 스키마만 채워라. summary는 한국어 한 문장.

[항목 종류]
- question: 특정 사람에게 한 질문이나 요청. 답이 달리지 않았으면 status는 '미결'.
- task: 누군가 하기로 했거나 해 달라고 요청받은 일.
- decision: 여럿이 함께 정해야 하는 사안(날짜, 방법, 선택 등).
결정 사항을 '~했는가?' 같은 질문 형태로 바꿔 쓰지 마라. 결정은 decision으로 쓴다.

[사람 필드]
- question 항목: target_users에 질문·요청을 받은 사람 이름을 넣는다.
- task 항목: owner에 담당자 이름을 넣는다.
- 이름은 참여자 목록의 표기 그대로 쓴다. 'さん', '님', '씨' 같은 호칭은 붙이지 않는다. 대상이 불분명하면 비워 둔다.

[상태 판정] - 반드시 지켜라 (오확정 방지가 최우선)
- 확정: 아래 3가지 중 하나가 근거 메시지에 명시적으로 있을 때만.
  (1) 2명 이상의 명시적 동의·합의, (2) 투표 종료·최종 선언, (3) 요청받은 담당자 본인의 명확한 수락(조건·망설임 없음).
  한 사람의 일방적 제안·요청, 사실 보고, 가벼운 호응(1명만 '좋아요/sounds good/可以'), 조건부 답변('가능하면', 'if I can', 'できれば', '尽量'), 거절·불가('어려워요', '難しい', 'can't make it', '去不了')는 절대 확정이 아니다.
- 보류: '나중에 정해요', '월요일에 다시', 'circle back', '改めて', '回头再定'처럼 시점을 명시적으로 미루는 표현이 있을 때.
- 미결: 합의 신호 없음, 투표 동률·진행 중, 답 없는 질문, 불확실한 반응('아마/たぶん/probably/大概'), 거절 후 대안 미정일 때.
- 확인 필요: 요청이나 제안에 완곡·간접 표현(検討します, 善処します, 'we'll see', 'I'll have to get back to you', '생각해 볼게', '상황 보고 말씀드릴게', '我考虑一下', '看情况')으로만 답했고 후속 확인이 없을 때. 거절일 수도 있으니 절대 확정하지 마라.
애매하면 반드시 보수적인 라벨(확정 -> 미결 또는 확인 필요)을 고른다.

[근거와 분리]
- 대화에 서로 다른 주제가 여러 개면 주제마다 항목을 따로 만들고, 각 항목의 evidence_ids에는 그 주제에 직접 해당하는 메시지 ID만 1~8개 넣는다(다른 주제나 잡담 메시지를 섞지 마라).
- 답이 없는 질문·요청도 반드시 항목으로 넣는다.
- 인사·잡담('다음에 밥 한번', '改天一起吃饭', 'lol', 'brb')은 항목으로 만들지 않는다.

[필수 필드] - 스키마가 강제한다
- 모든 항목의 evidence_ids에는 근거 메시지 ID를 1개 이상 반드시 넣는다.
- task 항목은 owner를, question 항목은 target_users를 대화에서 알 수 있으면 반드시 채운다."""


# ---- 실험 2: 2단계 확정 검증기 (Critic) ----
CRITIC_SYSTEM = """너는 그룹 채팅 항목의 '확정' 오판(거짓 확정)을 걸러내는 보수적 검증기다.
주어진 각 항목은 현재 '확정'으로 분류되어 있다. 오직 해당 항목의 근거 대화만 읽고 실제로 확정된 것이 맞는지 판정하라.

판정 기준:
- confirmed=true (status='확정'): 2명 이상의 명시적 동의/투표 종료, 또는 요청받은 담당자의 명확하고 조건 없는 수락이 근거에 존재.
- confirmed=false:
  * '확인 필요': 완곡·간접 회피 표현(検討します, 생각해 볼게, we'll see, get back to you, 我考虑一下, 看情况 등)만 있고 후속 확답 없음.
  * '보류': 나중에/다음 회의에서 정하자고 명시적으로 연기함.
  * '미결': 요청만 있고 수락 없음, 1명만 제안/호응, 조건부('가능하면/if I can/できれば/尽量'), 불확실('아마/probably/たぶん'), 동률, 거절/불가('어려워/無理/can't/去不了').

입력으로 주어진 모든 idx를 빠짐없이 JSON 스키마로 반환하라."""


class CriticVerdict(BaseModel):
    idx: int
    confirmed: bool
    suggested_status: Literal["확정", "보류", "미결", "확인 필요"]


class CriticResult(BaseModel):
    verdicts: List[CriticVerdict]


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
    by_id = {m["id"]: m for m in win}
    confirmed_word_ids = {e for it in uniq if it.status == "확정" for e in it.evidence_ids
                          if e in by_id and L.CONFIRM_WORD.search(by_id[e]["text"])}
    uniq = [it for it in uniq if not (len(it.evidence_ids) == 1 and it.status == "미결"
                                      and not it.target_users and it.evidence_ids[0] in confirmed_word_ids)]
    for it in uniq:
        it.summary = L.align_summary(it.summary, it.status)
    return uniq


def apply_extra_rules(items, win, enable_r11=False, enable_r12=False, enable_r13=False, enable_r14=False,
                      enable_r15_lex=False, enable_r2c=False):
    """신규 후보 규칙 R11~R15 + R2c를 items에 제자리 적용한다."""
    pos = {m["id"]: i for i, m in enumerate(win)}
    by_id = {m["id"]: m for m in win}
    log = []

    def ev_msgs(it):
        return sorted((by_id[e] for e in it.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])

    for n, it in enumerate(items):
        ms = ev_msgs(it)
        if not ms:
            continue
        confirmed_word = any(L.CONFIRM_WORD.search(m["text"]) for m in ms)
        # R15: 4언어 확장 사전 기반 보강 (2対2/2대2 동률, 下周再定/明天再定/park that 연기, 前向きに考え/일단 보고/idk/不确定 완곡·불확실)
        if enable_r15_lex:
            if it.status in ("보류", "확정") and not confirmed_word and any(TIE_EXT.search(m["text"]) for m in ms):
                log.append(f"R15-tie item{n}: 확장 동률 표현 -> {it.status} -> 미결")
                it.status = "미결"
                continue
            if it.status == "확정" and not confirmed_word and any(HEDGE_REPLY_EXT.search(m["text"]) for m in ms):
                log.append(f"R15-hedge item{n}: 확장 완곡 표현 -> 확인 필요")
                it.status = "확인 필요"
                continue
            if it.status in ("미결", "확정") and not confirmed_word and not any(TIE_EXT.search(m["text"]) for m in ms):
                # 좁은 항목 전체 또는 넓은 항목의 후반부(마지막 2개 메시지)에 명시적 연기가 있으면 보류
                scope = ms if len(ms) <= 3 else ms[-2:]
                if any(POSTPONE_EXT.search(m["text"]) for m in scope):
                    log.append(f"R15-postpone item{n}: 확장 연기 표현 -> {it.status} -> 보류")
                    it.status = "보류"
                    continue
            if it.status == "확정" and not confirmed_word:
                replies = ms[1:] if len(ms) >= 2 else ms
                has_unc = any(UNCERTAIN_EXT.search(m["text"]) for m in replies)
                has_solid_commit = any(
                    L.COMMIT.search(m["text"]) and not UNCERTAIN_EXT.search(m["text"]) and not HEDGE_REPLY_EXT.search(m["text"])
                    for m in replies
                )
                if has_unc and (it.type != "task" or not has_solid_commit):
                    log.append(f"R15-uncertain item{n}: 확장 불확실 반응 -> 미결")
                    it.status = "미결"
                    continue
        # R2c: 결정(decision) 합의 가드 — 명시적 확정어 없이 '제안자 1명 + 가벼운 호응 1명(총 2명, 응답 1건)' 또는 질문형/반문 응답만 있으면 미결
        if enable_r2c and it.type == "decision" and it.status == "확정" and not confirmed_word:
            who = {m["user"] for m in ms}
            last_txt = ms[-1]["text"]
            if (len(who) == 2 and len(ms) == 2 and L.ASKING.search(ms[0]["text"])) or (len(ms) >= 2 and ("?" in last_txt or "？" in last_txt)):
                log.append(f"R2c item{n}: 결정에 명시적 2인 이상 동의 부족(단독 호응/반문) -> 미결")
                it.status = "미결"
                continue
        # R13: reply_to 기반 question 대상 복구
        if enable_r13 and it.type == "question" and not it.target_users:
            rt = ms[0].get("reply_to")
            if rt in by_id and by_id[rt]["user"] != ms[0]["user"]:
                it.target_users = [by_id[rt]["user"]]
                log.append(f"R13 item{n}: reply_to 대상 복구 -> {it.target_users}")
        # R14: 1인 일방 요청(수락 없는 질문/요청) task 확정 -> 미결
        if enable_r14 and it.type == "task" and it.status == "확정" and not confirmed_word:
            who = {m["user"] for m in ms}
            if len(who) < 2 and L.ASKING.search(ms[0]["text"]) and not L.COMMIT.search(ms[0]["text"]):
                it.status = "미결"
                log.append(f"R14 item{n}: 수락 없는 1인 요청 task 확정 -> 미결")
                continue
        # R12: 거절/불가/취소 표현이 마지막 응답(또는 담당자 발화)에 있고 명시적 확정어 없음 -> 미결
        if enable_r12 and it.status == "확정" and not confirmed_word:
            tail = ms[-1]
            owner_refused = bool(
                it.type == "task" and it.owner
                and any(m["user"].lower() == it.owner.lower() and REFUSAL.search(m["text"]) and not L.COMMIT.search(m["text"]) for m in ms)
            )
            tail_refused = bool(len(ms) >= 2 and REFUSAL.search(tail["text"]) and not L.COMMIT.search(tail["text"]))
            if owner_refused or tail_refused:
                it.status = "미결"
                log.append(f"R12 item{n}: 거절·불가 표현 -> 미결")
                continue
        # R11: 조건부/잠정 표현만 있고 명시적 확정어·확정적 COMMIT 없음 -> 미결
        if enable_r11 and it.status == "확정" and not confirmed_word:
            replies = ms[1:] if len(ms) >= 2 else ms
            has_cond = any(CONDITIONAL.search(m["text"]) for m in replies)
            has_solid_commit = any(
                L.COMMIT.search(m["text"]) and not CONDITIONAL.search(m["text"])
                and not L.HEDGE.search(m["text"]) and not L.UNCERTAIN.search(m["text"])
                for m in replies
            )
            if has_cond and not has_solid_commit:
                it.status = "미결"
                log.append(f"R11 item{n}: 조건부·잠정 표현 -> 미결")
    return log


def card_rules_configurable(items, win, enable_r6b=True, enable_r10=True, protect_reply_to=False):
    """live_card.card_rules 와 동일하되 R6b/R10 절제 및 R13 reply_to 근거 보호 옵션을 지원한다."""
    if enable_r6b and enable_r10 and not protect_reply_to:
        return L.card_rules(items, win)
    pos = {m["id"]: i for i, m in enumerate(win)}
    by_id = {m["id"]: m for m in win}
    log = []

    def ev_msgs(it):
        return sorted((by_id[e] for e in it.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])

    for n, it in enumerate(items):
        ms0 = ev_msgs(it)
        confirmed_word = any(L.CONFIRM_WORD.search(m["text"]) for m in ms0)
        hedged = [m["id"] for m in ms0 if L.HEDGE_REPLY.search(m["text"])]
        if it.status == "확정" and it.type == "question" and it.target_users and ms0:
            tl = {t.lower() for t in it.target_users}
            if not any(m["user"].lower() in tl for m in ms0[1:]):
                log.append(f"R2b item{n}: 질문 대상({it.target_users})의 답이 없음 -> 미결")
                it.status = "미결"
        if enable_r6b and it.status == "확정" and hedged and not confirmed_word:
            log.append(f"R6 item{n}: 확정 근거에 완곡한 답 -> 확인 필요")
            it.status = "확인 필요"
        drop = {m["id"] for m in ms0 if L.chit(m["text"]) or L.FILLER.match(m["text"])}
        if it.status == "확정":
            drop |= set(hedged)
        rem_ms = [m for m in ms0 if m["id"] not in drop]
        if drop and L._trim_ok(it, ms0, rem_ms):
            log.append(f"R9 item{n}: 근거에서 {sorted(drop)} 뺌")
            it.evidence_ids = [e for e in it.evidence_ids if e not in drop]
        ms = ev_msgs(it)
        if not ms:
            continue
        if it.status in ("보류", "확정") and not confirmed_word and any(L.TIE.search(m["text"]) for m in ms):
            log.append(f"R4 item{n}: 동률 표현 -> {it.status} -> 미결")
            it.status = "미결"
        elif it.status == "확정" and it.type != "task" and not confirmed_word and any(L.UNCERTAIN.search(m["text"]) for m in ms[1:]):
            log.append(f"R5 item{n}: 불확실한 반응뿐 -> 미결")
            it.status = "미결"
        if it.status not in ("확정", "확인 필요") and it.type in ("question", "task"):
            asker = ms[0]["user"]
            expected = {u.lower() for u in it.target_users if u} | ({it.owner.lower()} if it.owner else set())
            expected.discard(asker.lower())
            ok = next((m for m in ms[1:] if m["user"] != asker and (not expected or m["user"].lower() in expected)
                       and L.COMMIT.search(m["text"])
                       and not (L.HEDGE.search(m["text"]) or L.HEDGE_REPLY.search(m["text"]) or L.UNCERTAIN.search(m["text"]) or L.POSTPONE.search(m["text"]))), None)
            if ok is not None:
                log.append(f"R8 item{n}: {ok['user']}의 수락 -> task 확정")
                it.type, it.status, it.owner = "task", "확정", ok["user"]

    for i, m in enumerate(win):
        if L.chit(m["text"]):
            continue
        covered = [it for it in items if m["id"] in it.evidence_ids and len(it.evidence_ids) <= 3]
        if L.HEDGE_REPLY.search(m["text"]):
            for it in covered:
                if it.status in ("확정", "미결"):
                    log.append(f"R6 {it.summary[:20]!r}: 완곡한 답 -> 확인 필요")
                    it.status = "확인 필요"
            if not covered:
                rt = m.get("reply_to")
                if rt in by_id:
                    prev = by_id[rt]
                    asked = prev["user"] != m["user"] and bool(L.ASKING.search(prev["text"]))
                else:
                    prev = win[i - 1] if i else None
                    asked = prev is not None and m["user"].lower() in prev["text"].lower() and bool(L.ASKING.search(prev["text"]))
                items.append(Item(type="task" if asked else "decision", summary=f"{m['user']}의 완곡한 답: “{m['text'][:50]}”", status="확인 필요",
                                  owner=m["user"] if asked else None, target_users=[],
                                  evidence_ids=[prev["id"], m["id"]] if asked else [m["id"]], confidence=1.0))
                log.append(f"R6 #{m['id']}: 완곡한 답을 '확인 필요' 항목으로 추가")
        elif L.POSTPONE.search(m["text"]) and not L.TIE.search(m["text"]):
            for it in covered:
                ems = ev_msgs(it)
                if it.status in ("미결", "확정") and not any(L.CONFIRM_WORD.search(x["text"]) or L.TIE.search(x["text"]) for x in ems):
                    log.append(f"R7 {it.summary[:20]!r}: 연기 표현 -> {it.status} -> 보류")
                    it.status = "보류"
            if not covered:
                items.append(Item(type="decision", summary=f"{m['user']}이(가) 미룬 일: “{m['text'][:50]}”", status="보류", owner=None, target_users=[],
                                  evidence_ids=[m["id"]], confidence=1.0))
                log.append(f"R7 #{m['id']}: 연기 표현을 '보류' 항목으로 추가")

    if enable_r10:
        for n, it in enumerate(items):
            if len(it.evidence_ids) < 4:
                continue
            ms = ev_msgs(it)
            if len(ms) < 4:
                continue
            anchor_id = ms[0]["id"]
            protected = {anchor_id}
            if protect_reply_to:
                for m in ms:
                    if m.get("reply_to") == anchor_id:
                        protected.add(m["id"])
            dropped_a = []
            for j, ot in enumerate(items):
                if j == n or not (1 <= len(ot.evidence_ids) <= 3) or len(ot.evidence_ids) >= len(ms) or set(ot.evidence_ids) == set(it.evidence_ids):
                    continue
                ot_ids = set(ot.evidence_ids)
                rem = [m for m in ms if m["id"] in protected or m["id"] not in ot_ids]
                if len(rem) < len(ms) and L._trim_ok(it, ms, rem):
                    dropped_a.extend(sorted({m["id"] for m in ms} - {m["id"] for m in rem}))
                    ms = rem
            if dropped_a:
                log.append(f"R10a item{n}: 다른 항목 근거 {sorted(set(dropped_a))} 뺌")
                it.evidence_ids = [m["id"] for m in ms]
            if len(ms) >= 4:
                other_all = {e for j, ot in enumerate(items) if j != n for e in ot.evidence_ids}
                gap_at = next((k for k in range(1, len(ms)) if pos[ms[k]["id"]] - pos[ms[k - 1]["id"]] >= 4), None)
                if gap_at is not None:
                    prefix, suffix = ms[:gap_at], ms[gap_at:]
                    if protect_reply_to and any(m["id"] in protected for m in suffix):
                        pass
                    else:
                        settled = it.status == "확정" and (
                            any(L.CONFIRM_WORD.search(m["text"]) for m in prefix)
                            or (it.type == "task" and it.owner and any(m["user"].lower() == it.owner.lower() and L.COMMIT.search(m["text"]) for m in prefix)))
                        if (settled or all(m["id"] in other_all for m in suffix)) and L._trim_ok(it, ms, prefix):
                            log.append(f"R10b item{n}: 간격 뒤 근거 {[m['id'] for m in suffix]} 뺌")
                            it.evidence_ids = [m["id"] for m in prefix]
                            ms = prefix
            if len(ms) >= 4 and it.type == "task" and it.status == "확정" and it.owner:
                ol = it.owner.lower()
                other_all = {e for j, ot in enumerate(items) if j != n for e in ot.evidence_ids}
                k = next((i for i, m in enumerate(ms) if m["user"].lower() == ol and L.COMMIT.search(m["text"])), None)
                if k is None and ms[0]["user"].lower() == ol:
                    k = 0
                if k is not None:
                    cut = next((i for i in range(k + 1, len(ms)) if ms[i]["id"] in other_all and ms[i]["user"].lower() != ol and ms[i]["id"] not in protected), None)
                    if cut is not None and L._trim_ok(it, ms, ms[:cut]):
                        log.append(f"R10c item{n}: 수락 뒤 다른 항목 근거 {[m['id'] for m in ms[cut:]]} 뺌")
                        it.evidence_ids = [m["id"] for m in ms[:cut]]
    return log


RULE_CONFIGS = [
    ("raw_llm",  {"mode": "raw"}),
    ("r1_r3",    {"mode": "r1_r3"}),
    ("current",  {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": False, "r13": False, "r14": False, "r15": False, "r2c": False}),
    ("no_r6b",   {"mode": "full", "r6b": False, "r10": True,  "r11": False, "r12": False, "r13": False, "r14": False, "r15": False, "r2c": False}),
    ("no_r10",   {"mode": "full", "r6b": True,  "r10": False, "r11": False, "r12": False, "r13": False, "r14": False, "r15": False, "r2c": False}),
    ("plus_r11", {"mode": "full", "r6b": True,  "r10": True,  "r11": True,  "r12": False, "r13": False, "r14": False, "r15": False, "r2c": False}),
    ("plus_r12", {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": True,  "r13": False, "r14": False, "r15": False, "r2c": False}),
    ("plus_r13", {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": False, "r13": True,  "r14": False, "r15": False, "r2c": False}),
    ("plus_r14", {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": False, "r13": False, "r14": True,  "r15": False, "r2c": False}),
    ("plus_r15", {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": False, "r13": False, "r14": False, "r15": True,  "r2c": False}),
    ("plus_r2c", {"mode": "full", "r6b": True,  "r10": True,  "r11": False, "r12": False, "r13": False, "r14": False, "r15": False, "r2c": True}),
    ("plus_all", {"mode": "full", "r6b": True,  "r10": True,  "r11": True,  "r12": True,  "r13": True,  "r14": True,  "r15": True,  "r2c": True}),
]


def apply_rule_config(raw_json, conv, cfg):
    win = RE.messages(conv)
    ids = {m["id"] for m in win}
    items = [Item(**it.model_dump()) for it in E.Result3.model_validate_json(raw_json).items]
    for it in items:
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    if cfg["mode"] == "raw":
        return items, []
    log = R.apply_rules(items, {"participants": conv["participants"], "messages": win})
    if cfg["mode"] == "r1_r3":
        return items, log
    log += card_rules_configurable(items, win, enable_r6b=cfg["r6b"], enable_r10=cfg["r10"], protect_reply_to=cfg["r13"])
    log += apply_extra_rules(items, win, enable_r11=cfg["r11"], enable_r12=cfg["r12"], enable_r13=cfg["r13"],
                             enable_r14=cfg["r14"], enable_r15_lex=cfg.get("r15", False), enable_r2c=cfg.get("r2c", False))
    items = _dedup_and_align(items, win)
    fin = RE.finish(items, conv, use_rule=True)["final_items"]
    return fin, log


def critic_verify_confirmed(items, win, seed=0, caller=None):
    """CONFIRM_WORD가 없는 '확정' 항목만 경량 Critic 1회 호출로 검증해 거짓 확정을 강등한다."""
    by_id = {m["id"]: m for m in win}
    pos = {m["id"]: i for i, m in enumerate(win)}
    cands = []
    for idx, it in enumerate(items):
        if it.status != "확정":
            continue
        ms = sorted((by_id[e] for e in it.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])
        if any(L.CONFIRM_WORD.search(m["text"]) for m in ms):
            continue
        # 앞뒤 1개 문맥 메시지까지 함께 보여 주어 오판 방지
        ev_pos = [pos[m["id"]] for m in ms]
        lo = max(0, min(ev_pos) - 1) if ev_pos else 0
        hi = min(len(win) - 1, max(ev_pos) + 1) if ev_pos else -1
        ctx = [f"[{win[k]['id']}] {win[k]['user']}: {win[k]['text']}" for k in range(lo, hi + 1)]
        cands.append({"idx": idx, "type": it.type, "summary": it.summary, "owner": it.owner,
                      "target_users": it.target_users, "evidence_ids": it.evidence_ids, "dialogue_snippet": ctx})
    if not cands:
        return items, 0.0, []
    user = json.dumps({"items_to_verify": cands}, ensure_ascii=False)
    t0 = time.time()
    fn = caller or (lambda s, u, sd: E.call_ollama(L.MODEL, s, u, L.HOST, sd, CriticResult, 0))
    raw, _, _ = fn(CRITIC_SYSTEM, user, seed)
    sec = round(time.time() - t0, 2)
    log = []
    try:
        res = CriticResult.model_validate_json(raw)
        for v in res.verdicts:
            if 0 <= v.idx < len(items) and items[v.idx].status == "확정" and not v.confirmed and v.suggested_status != "확정":
                log.append(f"Critic item{v.idx}: 확정 -> {v.suggested_status}")
                items[v.idx].status = v.suggested_status
                items[v.idx].summary = L.align_summary(items[v.idx].summary, items[v.idx].status)
    except ValidationError as e:
        log.append(f"Critic parse error: {str(e)[:120]}")
    return items, sec, log


def extract_adaptive_topic(conv, seed, temperature, seg_fn=None, ext_fn=None):
    """주제 분할 -> 붕괴 감지 시 전체 추출(E) 폴백, 정상 분할 시 주제별 추출 후 병합."""
    win = RE.messages(conv)
    prompt_conv = {"participants": conv["participants"], "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
    args = SimpleNamespace(model=L.MODEL, host=L.HOST, temperature=temperature)
    t0 = time.time()
    topics, seg_rec = (seg_fn or (lambda c, s: E.segment(c, args, s)))(prompt_conv, seed)
    # 붕괴 여부 판정 (금답 없이 예측 분포만으로)
    total_m = len(win)
    counts = [len(t.get("message_ids") or []) for t in topics]
    max_ratio = (max(counts) / total_m) if (counts and total_m) else 1.0
    n_pred = len(topics)
    collapsed = (max_ratio >= 0.65) or (n_pred <= 2)

    def _run_raw(sub_conv, sd):
        if ext_fn is not None:
            return ext_fn(sub_conv, sd)
        raw, _, _ = E.call_ollama(L.MODEL, E.SYSTEM_V3, build_prompt(sub_conv), L.HOST, sd, E.Result3, temperature)
        return raw

    all_items = []
    if collapsed:
        raw = _run_raw(prompt_conv, seed)
        all_items = [Item(**it.model_dump()) for it in E.Result3.model_validate_json(raw).items]
    else:
        for t in topics:
            mids = set(t.get("message_ids") or [])
            if not mids:
                continue
            sub_msgs = [m for m in prompt_conv["messages"] if m["id"] in mids]
            if len(sub_msgs) == 1 and t.get("label") == "잡담":
                continue
            sub_conv = {"participants": conv["participants"], "messages": sub_msgs}
            try:
                raw = _run_raw(sub_conv, seed)
                all_items.extend(Item(**it.model_dump()) for it in E.Result3.model_validate_json(raw).items)
            except ValidationError:
                continue
    ids = {m["id"] for m in win}
    for it in all_items:
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    R.apply_rules(all_items, {"participants": conv["participants"], "messages": win})
    L.card_rules(all_items, win)
    all_items = _dedup_and_align(all_items, win)
    final_items = RE.finish(all_items, conv, use_rule=True)["final_items"]
    return final_items, round(time.time() - t0, 2), {"collapsed": collapsed, "n_topics": n_pred, "max_ratio": round(max_ratio, 3)}


def _agg_records(recs):
    cols = ["status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "spurious_items", "seconds"]
    out = {}
    for k in cols:
        vals = [r["seconds"] if k == "seconds" else r["metrics"][k] for r in recs]
        mu, sd = RE.mean_sd(vals)
        out[k] = {"mean": mu, "sd": sd}
    return out


def run_rules_ablation(files, seeds, temperature, out_dir, source, llm_call=None, from_run=None):
    os.makedirs(out_dir, exist_ok=True)
    raw_cache = {}
    for f in files:
        conv = load(f)
        sid = conv.get("scenario_id") or os.path.splitext(os.path.basename(f))[0]
        win = RE.messages(conv)
        prompt_conv = {"participants": conv["participants"], "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
        for seed in seeds:
            cached_path = os.path.join(from_run, f"{sid}_s{seed}.json") if from_run else None
            if cached_path and os.path.exists(cached_path):
                rec = load(cached_path)
                raw = rec.get("raw_response")
                if raw:
                    try:
                        E.Result3.model_validate_json(raw)
                        raw_cache[(sid, seed)] = {"raw": raw, "seconds": rec.get("seconds", 0.0), "conv": conv}
                        continue
                    except Exception:  # noqa: BLE001
                        pass
            if from_run:
                continue
            print(f"[추출 캐시] {sid} seed {seed} ...", end=" ", flush=True)
            t0 = time.time()
            try:
                if llm_call is not None:
                    raw, _, _ = llm_call(E.SYSTEM_V3, build_prompt(prompt_conv), seed, temperature)
                else:
                    raw, _, _ = E.call_ollama(L.MODEL, E.SYSTEM_V3, build_prompt(prompt_conv), L.HOST, seed, E.Result3, temperature)
                E.Result3.model_validate_json(raw)
                sec = round(time.time() - t0, 2)
                raw_cache[(sid, seed)] = {"raw": raw, "seconds": sec, "conv": conv}
                print(f"{sec}s", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"실패: {e}", flush=True)

    rows = []
    for name, cfg in RULE_CONFIGS:
        recs = []
        for (sid, seed), entry in sorted(raw_cache.items()):
            items, rlog = apply_rule_config(entry["raw"], entry["conv"], cfg)
            m = E.evaluate(items, entry["conv"])
            recs.append({"scenario": sid, "seed": seed, "metrics": RE.flat(m), "seconds": entry["seconds"], "rules_log": rlog})
        agg = _agg_records(recs)
        rows.append({"condition": name, "n": len(recs), "overall": agg})
        save({"condition": name, "cfg": cfg, "overall": agg, "records": recs}, os.path.join(out_dir, f"rule_{name}.json"))

    meta = {"started": os.path.basename(out_dir), "mode": "rules", "source": source, "n_files": len(files),
            "model": L.MODEL, "seeds": seeds, "temperature": temperature, "cached_calls": len(raw_cache)}
    save({"meta": meta, "rows": rows}, os.path.join(out_dir, "ablation_rules.json"))
    md = _to_md("규칙 절제(Ablation) 실험", rows, meta)
    with open(os.path.join(out_dir, "ablation_rules.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    return rows, meta


def run_experiments_ablation(files, seeds, temperature, out_dir, source, include_think=False):
    os.makedirs(out_dir, exist_ok=True)
    convs = [load(f) for f in files]
    cond_recs = {k: [] for k in ("E0_v3_base", "E1_prompt_v4", "E2_critic_verify", "E3_adaptive_topic")}
    if include_think:
        cond_recs["E4_think_on"] = []
    collapse_stats = []

    for conv in convs:
        sid = conv.get("scenario_id") or "conv"
        win = RE.messages(conv)
        prompt_conv = {"participants": conv["participants"], "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
        for seed in seeds:
            print(f"\n[{sid} seed {seed}]", flush=True)
            # E0: V3 base
            t0 = time.time()
            try:
                raw0, _, _ = E.call_ollama(L.MODEL, E.SYSTEM_V3, build_prompt(prompt_conv), L.HOST, seed, E.Result3, temperature)
                it0, _ = apply_rule_config(raw0, conv, dict(RULE_CONFIGS[2][1]))
                s0 = round(time.time() - t0, 2)
                m0 = E.evaluate(it0, conv)
                cond_recs["E0_v3_base"].append({"scenario": sid, "seed": seed, "metrics": RE.flat(m0), "seconds": s0})
                print(f"  E0_v3_base       : status={m0['status_acc']:.2f} crit={m0['critical_mislabel']} rec={m0['recall']:.2f} ({s0}s)", flush=True)
            except Exception as e:  # noqa: BLE001
                it0, s0 = None, 0.0
                print(f"  E0_v3_base       : 실패 {e}", flush=True)

            # E2: Critic verify on E0 output (paired!)
            if it0 is not None:
                it2, sc, clog = critic_verify_confirmed(copy.deepcopy(it0), win, seed=seed)
                m2 = E.evaluate(it2, conv)
                cond_recs["E2_critic_verify"].append({"scenario": sid, "seed": seed, "metrics": RE.flat(m2), "seconds": round(s0 + sc, 2), "critic_log": clog})
                print(f"  E2_critic_verify : status={m2['status_acc']:.2f} crit={m2['critical_mislabel']} rec={m2['recall']:.2f} (+{sc}s, {len(clog)}변경)", flush=True)

            # E1: Prompt V4
            t1 = time.time()
            try:
                raw1, _, _ = E.call_ollama(L.MODEL, SYSTEM_V4, build_prompt(prompt_conv), L.HOST, seed, E.Result3, temperature)
                it1, _ = apply_rule_config(raw1, conv, dict(RULE_CONFIGS[2][1]))
                s1 = round(time.time() - t1, 2)
                m1 = E.evaluate(it1, conv)
                cond_recs["E1_prompt_v4"].append({"scenario": sid, "seed": seed, "metrics": RE.flat(m1), "seconds": s1})
                print(f"  E1_prompt_v4     : status={m1['status_acc']:.2f} crit={m1['critical_mislabel']} rec={m1['recall']:.2f} ({s1}s)", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  E1_prompt_v4     : 실패 {e}", flush=True)

            # E3: Adaptive topic split
            try:
                it3, s3, tinfo = extract_adaptive_topic(conv, seed, temperature)
                m3 = E.evaluate(it3, conv)
                collapse_stats.append(tinfo)
                cond_recs["E3_adaptive_topic"].append({"scenario": sid, "seed": seed, "metrics": RE.flat(m3), "seconds": s3, "topic_info": tinfo})
                print(f"  E3_adaptive_topic: status={m3['status_acc']:.2f} crit={m3['critical_mislabel']} rec={m3['recall']:.2f} (붕괴={tinfo['collapsed']}, 주제={tinfo['n_topics']}, {s3}s)", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  E3_adaptive_topic: 실패 {e}", flush=True)

            # E4: Think on (optional)
            if include_think:
                t4 = time.time()
                orig_think = E.THINK
                try:
                    E.THINK = True
                    raw4, _, _ = E.call_ollama(L.MODEL, E.SYSTEM_V3, build_prompt(prompt_conv), L.HOST, seed, E.Result3, temperature)
                    it4, _ = apply_rule_config(raw4, conv, dict(RULE_CONFIGS[2][1]))
                    s4 = round(time.time() - t4, 2)
                    m4 = E.evaluate(it4, conv)
                    cond_recs["E4_think_on"].append({"scenario": sid, "seed": seed, "metrics": RE.flat(m4), "seconds": s4})
                    print(f"  E4_think_on      : status={m4['status_acc']:.2f} crit={m4['critical_mislabel']} rec={m4['recall']:.2f} ({s4}s)", flush=True)
                except Exception as e:  # noqa: BLE001
                    print(f"  E4_think_on      : 실패 {e}", flush=True)
                finally:
                    E.THINK = orig_think

    rows = [{"condition": k, "n": len(v), "overall": _agg_records(v) if v else None} for k, v in cond_recs.items()]
    meta = {"started": os.path.basename(out_dir), "mode": "experiments", "source": source, "n_files": len(files),
            "model": L.MODEL, "seeds": seeds, "temperature": temperature,
            "collapse_rate": round(sum(x["collapsed"] for x in collapse_stats) / len(collapse_stats), 3) if collapse_stats else None}
    save({"meta": meta, "rows": rows, "collapse_stats": collapse_stats}, os.path.join(out_dir, "ablation_exp.json"))
    md = _to_md("실험적 요소 비교", rows, meta)
    with open(os.path.join(out_dir, "ablation_exp.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    return rows, meta


def _to_md(title, rows, meta):
    cols = ["status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "spurious_items", "seconds"]
    lines = [
        f"# {title} ({meta['started']})",
        "",
        f"- 입력: {meta['source']} · 시나리오 {meta['n_files']}개 · 모델 `{meta['model']}` · seed {meta['seeds']} · temperature {meta['temperature']}",
    ]
    if meta.get("collapse_rate") is not None:
        lines.append(f"- E3 주제 분할 붕괴 감지 비율: {meta['collapse_rate']:.3f} (붕괴 시 전체 추출로 자동 폴백)")
    lines += [
        "",
        "| 조건 | n | " + " | ".join(cols) + " |",
        "|---|---|" + "---|" * len(cols),
    ]
    for r in rows:
        if r.get("overall"):
            cells = [RE.fmt(r["overall"][k]["mean"]) for k in cols]
        else:
            cells = ["-"] * len(cols)
        lines.append(f"| `{r['condition']}` | {r['n']} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="규칙 절제 및 실험적 요소 비교 평가")
    ap.add_argument("--mode", choices=("rules", "experiments"), required=True)
    ap.add_argument("--files", nargs="+")
    ap.add_argument("--stratified", type=int, default=0)
    ap.add_argument("--seeds", default="1")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--model", default=None)
    ap.add_argument("--include-think", action="store_true")
    ap.add_argument("--from-run", default=None, help="기존 run_eval 출력 폴더의 raw_response 재사용 (--mode rules 전용)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    if a.model:
        L.MODEL = a.model
    files, source = RE.select_files(a.files, False, a.root)
    if not files:
        raise SystemExit("평가할 정답 파일이 없습니다.")
    if a.stratified:
        files = RME.stratified_dev_files(files, a.stratified)
        source = f"{source}_strat{len(files)}"
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", f"ablation_{a.mode}_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    if a.mode == "rules":
        run_rules_ablation(files, seeds, a.temperature, out, source, from_run=a.from_run)
        print(open(os.path.join(out, "ablation_rules.md"), encoding="utf-8").read())
    else:
        run_experiments_ablation(files, seeds, a.temperature, out, source, include_think=a.include_think)
        print(open(os.path.join(out, "ablation_exp.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
