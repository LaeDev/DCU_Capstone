from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any, Sequence

from core.extractor import Item

HONORIFICS = re.compile(r"(さん|くん|ちゃん|님|씨|-san)$")
_KO_CHO = ("g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h")
_KO_JUNG = ("a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i")
_KO_JONG = ("", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "p", "s", "t", "p", "t", "m", "p", "p", "s", "ss", "ng", "t", "t", "k", "t", "p", "t")

ASKING = re.compile(
    r"[?\uff1f]|주세요|줄 수 있|해줄래|해 줄래|ください|お願い|can you|could you|would you|please|请|麻烦|能不能|帮我",
    re.I,
)

# 시연 UI 강조와 잡담(chit) 판정에 쓰이는 완곡 표현 사전
HEDGE = re.compile(
    r"前向きに検討|検討(?:します|しておきます|させて)|善処します|考えておきます|また今度|機会があれば|行けたら行く"
    r"|다음에 (?:밥|한번|봐요|보자)|언제 (?:밥|한번)|생각해 ?볼게|검토해 ?볼게|나중에 (?:얘기|보자|봐요)|가능하면|될 수도"
    r"|circle back|we'?ll see|let me think|maybe (?:later|next time)|i'?ll (?:consider|think about)|if i can"
    r"|考虑(?:一下|考虑|看看)|研究(?:一下|研究)|再看看|再说吧|看情况|改天|有机会|尽量",
    re.I,
)

TIE = re.compile(
    r"(?<![\d:])(\d+)\s*(?:[:\-–対대]|to|vs\.?)\s*\1(?![\d:])|\btied?\b|동률|同数|引き分け|平票|打平",
    re.I,
)
UNCERTAIN = re.compile(
    r"たぶん|多分|かも|\bmaybe\b|\bprobably\b|\bperhaps\b|\bI guess\b|\bidk\b|\bnot sure\b|아마|글쎄|모르겠|也许|大概|可能|不确定|说不准",
    re.I,
)
# 중국어 단독 '确定'은 "확실해?" 같은 의문문에도 쓰이므로 완료형 표현만 잡는다.
CONFIRM_WORD = re.compile(
    r"확정|confirmed|\bagreed\b|決定|確定|決まり|确定了|定了|就这么定|决定了",
    re.I,
)
# 시간 표현 뒤의 '再说吧'(以后再说吧 등)는 완곡이 아니라 명시적 연기로 분류해야 한다.
HEDGE_REPLY = re.compile(
    r"検討(?:します|しておきます|させて)|善処します|考えて(?:おきます|みます)|前向きに考え|行けたら行く|調整してみ"
    r"|we'?ll see|let me think|i'?ll think about|get back to you|let you know later|hard to say|see how"
    r"|생각해 ?볼게|검토해 ?볼게|일단\s*보고|상황\s*(?:좀\s*)?보고"
    r"|考虑(?:一下|考虑|看看|的)|研究(?:一下|研究)|再看看|(?<![后头天次点周月])再说吧|看情况",
    re.I,
)
POSTPONE = re.compile(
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
SOCIAL = re.compile(r"밥|ご飯|飯|coffee|drinks?\b|lunch|dinner|吃饭|吃个饭|喝咖啡|喝一杯|喝酒", re.I)
FILLER = re.compile(r"^\s*(?:brb|lol|lmao|haha+|sure,?\s*sometime!?|ㅋ+|ㅎ+|ㅇㅇ|ㄷㄷ|草+|笑+|哈哈+|嗯+)\s*[!?.~]*\s*$", re.I)
# "I'll have to get back", "생각할게", "我来不了", "我会考虑" 같은 유보나 거절 표현이 수락으로 과매칭되지 않게 제외한다.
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


def _ko_to_latin(text: str) -> str:
    out: list[str] = []
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            idx = code - 0xAC00
            out.append(_KO_CHO[idx // 588] + _KO_JUNG[(idx % 588) // 28] + _KO_JONG[idx % 28])
        else:
            out.append(ch)
    return "".join(out)


def _phonetic(text: str) -> str:
    s = re.sub(r"[^a-z]", "", text.lower())
    s = s.replace("eu", "").replace("ks", "x").replace("ph", "p").replace("ck", "k").replace("ch", "k")
    s = s.replace("c", "k").replace("r", "l").replace("v", "b").replace("f", "p").replace("z", "j")
    return re.sub(r"(.)\1+", r"\1", s)


def norm_name(name: str | None, participants: Sequence[str]) -> str | None:
    if not name:
        return name
    cleaned = HONORIFICS.sub("", name.strip())
    for participant in participants:
        if participant.lower() == cleaned.lower():
            return participant
    # LLM이 라틴 이름을 한글로 음차하는 경우('에마' -> 'Emma')를 보정하되, 후보 간 점수 차가 작으면 손대지 않는다.
    if any(0xAC00 <= ord(ch) <= 0xD7A3 for ch in cleaned):
        key = _phonetic(_ko_to_latin(cleaned))
        if len(key) >= 2:
            scored: list[tuple[float, str]] = []
            for participant in participants:
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9 _.-]*", participant):
                    pk = _phonetic(participant)
                    if pk:
                        scored.append((SequenceMatcher(None, key, pk).ratio(), participant))
            scored.sort(reverse=True)
            if scored and scored[0][0] >= 0.80 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.15):
                return scored[0][1]
    return cleaned


def apply_rules(items: list[Item], conv: dict[str, Any]) -> list[str]:
    """기본 가드레일(R1 근거 없음, R2 발화자 2명 미만 확정, R3 이름 정규화)을 제자리에서 적용한다."""
    log: list[str] = []
    speakers = {m["id"]: m["user"] for m in conv["messages"]}
    parts = list(conv["participants"])
    for idx, it in enumerate(items):
        owner = norm_name(it.owner, parts)
        if owner != it.owner:
            log.append(f"R3 item{idx} owner {it.owner!r} -> {owner!r}")
            it.owner = owner
        targets = [norm_name(x, parts) or x for x in it.target_users]
        if targets != it.target_users:
            log.append(f"R3 item{idx} target_users {it.target_users!r} -> {targets!r}")
            it.target_users = targets
        if it.status == "확정" and not it.evidence_ids:
            it.status = "확인 필요"
            log.append(f"R1 item{idx}: 근거 없는 확정 -> 확인 필요")
        if it.status == "확정" and it.type in ("decision", "question"):
            who = {speakers[e] for e in it.evidence_ids if e in speakers}
            if len(who) < 2:
                it.status = "미결"
                log.append(f"R2 item{idx}: 발화자 {len(who)}명뿐인 {it.type} 확정 -> 미결")
    return log


def hedge_phrases(text: str) -> list[str]:
    return [m.group(0) for m in HEDGE.finditer(text)]


def chit(text: str) -> bool:
    """'다음에 밥 한번' 같은 인사치레만 걸러내고, circle back 같은 명시적 연기는 제외한다."""
    return bool(HEDGE.search(text) and SOCIAL.search(text) and not POSTPONE.search(text))


def align_summary(summary: str, status: str) -> str:
    """규칙이 상태를 바꾼 뒤 요약 문장 끝표현과 배지가 충돌하는 경우를 정리한다."""
    s = summary.strip()
    # 규칙으로 생성한 인용문("...", 「...」)은 원문을 그대로 둬야 한다.
    if not s or "“" in s or "「" in s:
        return s
    if status != "확정":
        match = _FINAL_CLAUSE.match(s)
        if match:
            return f"{match.group(1).strip()} ({match.group(2).strip()})"
        s2 = _FINAL_TAIL.sub("", s).strip()
        return s2 or s
    s2 = _CONF_NEED_DECIDE.sub(" 결정", s)
    s2 = _CONF_CHECK_REQ.sub(" 확인", s2)
    s2 = _CONF_REQ_TAIL.sub("", s2)
    s2 = _CONF_Q_TAIL.sub("", s2).strip()
    return s2 or s


def _trim_ok(item: Item, orig_ms: list[dict[str, Any]], rem_ms: list[dict[str, Any]]) -> bool:
    """근거 ID를 덜어낸 뒤에도 현재 상태와 담당자를 뒷받침하는 핵심 메시지가 남는지 검증한다."""
    if not rem_ms:
        return False
    if item.status == "확정" and item.type in ("decision", "question") and len({m["user"] for m in rem_ms}) < 2:
        return False
    if item.status == "확정" and any(CONFIRM_WORD.search(m["text"]) for m in orig_ms) and not any(CONFIRM_WORD.search(m["text"]) for m in rem_ms):
        return False
    if item.status == "미결" and any(TIE.search(m["text"]) for m in orig_ms) and not any(TIE.search(m["text"]) for m in rem_ms):
        return False
    if item.status == "보류" and any(POSTPONE.search(m["text"]) for m in orig_ms) and not any(POSTPONE.search(m["text"]) for m in rem_ms):
        return False
    if item.status == "확인 필요" and any(HEDGE_REPLY.search(m["text"]) for m in orig_ms) and not any(HEDGE_REPLY.search(m["text"]) for m in rem_ms):
        return False
    if item.type == "task" and item.owner:
        owner_l = item.owner.lower()
        if any(m["user"].lower() == owner_l for m in orig_ms) and not any(m["user"].lower() == owner_l for m in rem_ms):
            return False
    return True


def _ev_msgs(item: Item, by_id: dict[int, dict[str, Any]], pos: dict[int, int]) -> list[dict[str, Any]]:
    return sorted((by_id[e] for e in item.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])


def _apply_item_status_rules(
    idx: int,
    item: Item,
    by_id: dict[int, dict[str, Any]],
    pos: dict[int, int],
    log: list[str],
) -> None:
    ms0 = _ev_msgs(item, by_id, pos)
    confirmed_word = any(CONFIRM_WORD.search(m["text"]) for m in ms0)
    hedged = [m["id"] for m in ms0 if HEDGE_REPLY.search(m["text"])]

    if item.status == "확정" and item.type == "question" and item.target_users and ms0:
        targets_l = {t.lower() for t in item.target_users}
        if not any(m["user"].lower() in targets_l for m in ms0[1:]):
            log.append(f"R2b item{idx}: 질문 대상({item.target_users})의 답이 없음 -> 미결")
            item.status = "미결"

    if item.status == "확정" and hedged and not confirmed_word:
        log.append(f"R6 item{idx}: 확정 근거에 완곡한 답 -> 확인 필요")
        item.status = "확인 필요"

    # 명시적 확정 항목에 잡담이나 다른 주제의 완곡 답이 딸려 들어온 경우 근거에서만 빼낸다.
    drop = {m["id"] for m in ms0 if chit(m["text"]) or FILLER.match(m["text"])}
    if item.status == "확정":
        drop |= set(hedged)
    rem_ms = [m for m in ms0 if m["id"] not in drop]
    if drop and _trim_ok(item, ms0, rem_ms):
        log.append(f"R9 item{idx}: 근거에서 {sorted(drop)} 뺌")
        item.evidence_ids = [e for e in item.evidence_ids if e not in drop]

    ms = _ev_msgs(item, by_id, pos)
    if not ms:
        return

    if item.status in ("보류", "확정") and not confirmed_word and any(TIE.search(m["text"]) for m in ms):
        log.append(f"R4 item{idx}: 동률 표현 -> {item.status} -> 미결")
        item.status = "미결"
    elif item.status == "확정" and not confirmed_word and any(UNCERTAIN.search(m["text"]) for m in ms[1:]):
        has_solid = any(
            COMMIT.search(m["text"]) and not UNCERTAIN.search(m["text"]) and not HEDGE_REPLY.search(m["text"])
            for m in ms[1:]
        )
        if item.type != "task" or not has_solid:
            log.append(f"R5 item{idx}: 불확실한 반응뿐 -> 미결")
            item.status = "미결"

    # 질문형 제안 뒤에 가벼운 호응 한 줄만 있거나 마지막이 반문으로 끝나면 합의 완료로 보지 않는다.
    if item.type == "decision" and item.status == "확정" and not confirmed_word:
        who = {m["user"] for m in ms}
        last_txt = ms[-1]["text"]
        if (len(who) == 2 and len(ms) == 2 and ASKING.search(ms[0]["text"])) or (
            len(ms) >= 2 and ("?" in last_txt or "？" in last_txt)
        ):
            log.append(f"R2c item{idx}: 결정에 명시적 2인 이상 동의 부족(단독 호응/반문) -> 미결")
            item.status = "미결"

    if item.status in ("미결", "확정") and len(ms) >= 4 and not confirmed_word and not any(TIE.search(m["text"]) for m in ms):
        if any(POSTPONE.search(m["text"]) for m in ms[-2:]):
            log.append(f"R7 item{idx}: 후반 연기 표현 -> {item.status} -> 보류")
            item.status = "보류"

    if item.status == "확정" and not confirmed_word:
        replies = ms[1:] if len(ms) >= 2 else ms
        has_cond = any(CONDITIONAL.search(m["text"]) for m in replies)
        has_solid = any(
            COMMIT.search(m["text"])
            and not CONDITIONAL.search(m["text"])
            and not HEDGE.search(m["text"])
            and not UNCERTAIN.search(m["text"])
            for m in replies
        )
        if has_cond and not has_solid:
            log.append(f"R11 item{idx}: 조건부·잠정 표현 -> 미결")
            item.status = "미결"

    if item.status == "확정" and not confirmed_word:
        owner_ref = bool(
            item.type == "task"
            and item.owner
            and any(
                m["user"].lower() == item.owner.lower()
                and REFUSAL.search(m["text"])
                and not COMMIT.search(m["text"])
                for m in ms
            )
        )
        tail_ref = bool(len(ms) >= 2 and REFUSAL.search(ms[-1]["text"]) and not COMMIT.search(ms[-1]["text"]))
        if owner_ref or tail_ref:
            log.append(f"R12 item{idx}: 거절·불가 표현 -> 미결")
            item.status = "미결"

    if item.type == "question" and not item.target_users:
        rt = ms[0].get("reply_to")
        if rt in by_id and by_id[rt]["user"] != ms[0]["user"]:
            item.target_users = [by_id[rt]["user"]]
            log.append(f"R13 item{idx}: reply_to 대상 복구 -> {item.target_users}")

    # 이미 '확인 필요'로 내려간 항목이나 유보 표현이 섞인 답장은 수락(R8)으로 덮어쓰지 않는다.
    if item.status not in ("확정", "확인 필요") and item.type in ("question", "task"):
        asker = ms[0]["user"]
        expected = {u.lower() for u in item.target_users if u} | ({item.owner.lower()} if item.owner else set())
        expected.discard(asker.lower())
        accepted = next(
            (
                m
                for m in ms[1:]
                if m["user"] != asker
                and (not expected or m["user"].lower() in expected)
                and COMMIT.search(m["text"])
                and not (
                    HEDGE.search(m["text"])
                    or HEDGE_REPLY.search(m["text"])
                    or UNCERTAIN.search(m["text"])
                    or POSTPONE.search(m["text"])
                    or CONDITIONAL.search(m["text"])
                    or REFUSAL.search(m["text"])
                )
            ),
            None,
        )
        if accepted is not None:
            log.append(f"R8 item{idx}: {accepted['user']}의 수락 -> task 확정")
            item.type, item.status, item.owner = "task", "확정", accepted["user"]


def _recover_untracked_messages(
    items: list[Item],
    win: list[dict[str, Any]],
    by_id: dict[int, dict[str, Any]],
    pos: dict[int, int],
    log: list[str],
) -> None:
    """LLM이 누락하거나 오판한 완곡한 답(R6)과 연기 표현(R7)을 메시지 단위로 보강한다."""
    for i, msg in enumerate(win):
        if chit(msg["text"]):
            continue
        covered = [it for it in items if msg["id"] in it.evidence_ids and len(it.evidence_ids) <= 3]
        if HEDGE_REPLY.search(msg["text"]):
            for it in covered:
                if it.status in ("확정", "미결"):
                    log.append(f"R6 {it.summary[:20]!r}: 완곡한 답 -> 확인 필요")
                    it.status = "확인 필요"
            if not covered:
                rt = msg.get("reply_to")
                if rt in by_id:
                    prev = by_id[rt]
                    asked = prev["user"] != msg["user"] and bool(ASKING.search(prev["text"]))
                else:
                    prev = win[i - 1] if i else None
                    asked = (
                        prev is not None
                        and msg["user"].lower() in prev["text"].lower()
                        and bool(ASKING.search(prev["text"]))
                    )
                items.append(
                    Item(
                        type="task" if asked else "decision",
                        summary=f"{msg['user']}의 완곡한 답: “{msg['text'][:50]}”",
                        status="확인 필요",
                        owner=msg["user"] if asked else None,
                        target_users=[],
                        evidence_ids=[prev["id"], msg["id"]] if asked and prev is not None else [msg["id"]],
                        confidence=1.0,
                    )
                )
                log.append(f"R6 #{msg['id']}: 완곡한 답을 '확인 필요' 항목으로 추가")
        elif POSTPONE.search(msg["text"]) and not TIE.search(msg["text"]):
            for it in covered:
                ems = _ev_msgs(it, by_id, pos)
                if it.status in ("미결", "확정") and not any(
                    CONFIRM_WORD.search(x["text"]) or TIE.search(x["text"]) for x in ems
                ):
                    log.append(f"R7 {it.summary[:20]!r}: 연기 표현 -> {it.status} -> 보류")
                    it.status = "보류"
            if not covered:
                items.append(
                    Item(
                        type="decision",
                        summary=f"{msg['user']}이(가) 미룬 일: “{msg['text'][:50]}”",
                        status="보류",
                        owner=None,
                        target_users=[],
                        evidence_ids=[msg["id"]],
                        confidence=1.0,
                    )
                )
                log.append(f"R7 #{msg['id']}: 연기 표현을 '보류' 항목으로 추가")


def _narrow_wide_evidence(
    items: list[Item],
    by_id: dict[int, dict[str, Any]],
    pos: dict[int, int],
    log: list[str],
) -> None:
    """4개 이상 근거를 잡은 항목이 옆 주제 메시지를 침범했을 때 불변식을 유지하며 잘라낸다."""
    for idx, item in enumerate(items):
        if len(item.evidence_ids) < 4:
            continue
        ms = _ev_msgs(item, by_id, pos)
        if len(ms) < 4:
            continue

        # 다른 좁은 항목(<=3)의 근거는 빼되 첫 발화는 유지한다.
        dropped_a: list[int] = []
        for other_idx, other in enumerate(items):
            if (
                other_idx == idx
                or not (1 <= len(other.evidence_ids) <= 3)
                or len(other.evidence_ids) >= len(ms)
                or set(other.evidence_ids) == set(item.evidence_ids)
            ):
                continue
            other_ids = set(other.evidence_ids)
            rem = [m for m in ms if m["id"] == ms[0]["id"] or m["id"] not in other_ids]
            if len(rem) < len(ms) and _trim_ok(item, ms, rem):
                dropped_a.extend(sorted({m["id"] for m in ms} - {m["id"] for m in rem}))
                ms = rem
        if dropped_a:
            log.append(f"R10a item{idx}: 다른 항목 근거 {sorted(set(dropped_a))} 뺌")
            item.evidence_ids = [m["id"] for m in ms]

        # 메시지 간격이 4 이상 벌어졌고 앞부분에서 이미 확정됐거나 뒷부분이 전부 타 항목이면 뒤를 잘라낸다.
        if len(ms) >= 4:
            other_all = {e for j, ot in enumerate(items) if j != idx for e in ot.evidence_ids}
            gap_at = next((k for k in range(1, len(ms)) if pos[ms[k]["id"]] - pos[ms[k - 1]["id"]] >= 4), None)
            if gap_at is not None:
                prefix, suffix = ms[:gap_at], ms[gap_at:]
                settled = item.status == "확정" and (
                    any(CONFIRM_WORD.search(m["text"]) for m in prefix)
                    or (
                        item.type == "task"
                        and item.owner
                        and any(m["user"].lower() == item.owner.lower() and COMMIT.search(m["text"]) for m in prefix)
                    )
                )
                if (settled or all(m["id"] in other_all for m in suffix)) and _trim_ok(item, ms, prefix):
                    log.append(f"R10b item{idx}: 간격 뒤 근거 {[m['id'] for m in suffix]} 뺌")
                    item.evidence_ids = [m["id"] for m in prefix]
                    ms = prefix

        if len(ms) >= 4 and item.type == "task" and item.status == "확정" and item.owner:
            owner_l = item.owner.lower()
            other_all = {e for j, ot in enumerate(items) if j != idx for e in ot.evidence_ids}
            accept_idx = next(
                (i for i, m in enumerate(ms) if m["user"].lower() == owner_l and COMMIT.search(m["text"])),
                None,
            )
            if accept_idx is None and ms[0]["user"].lower() == owner_l:
                accept_idx = 0
            if accept_idx is not None:
                cut = next(
                    (i for i in range(accept_idx + 1, len(ms)) if ms[i]["id"] in other_all and ms[i]["user"].lower() != owner_l),
                    None,
                )
                if cut is not None and _trim_ok(item, ms, ms[:cut]):
                    log.append(f"R10c item{idx}: 수락 뒤 다른 항목 근거 {[m['id'] for m in ms[cut:]]} 뺌")
                    item.evidence_ids = [m["id"] for m in ms[:cut]]


def card_rules(items: list[Item], win: list[dict[str, Any]]) -> list[str]:
    pos = {m["id"]: i for i, m in enumerate(win)}
    by_id = {m["id"]: m for m in win}
    log: list[str] = []

    for idx, item in enumerate(items):
        _apply_item_status_rules(idx, item, by_id, pos, log)
    _recover_untracked_messages(items, win, by_id, pos, log)
    _narrow_wide_evidence(items, by_id, pos, log)
    return log


def _merge_status(s1: str, s2: str) -> str:
    if s1 == s2:
        return s1
    if {s1, s2} == {"미결", "보류"}:
        return "보류"
    order = ("확인 필요", "미결", "보류", "확정")
    return min((s1, s2), key=lambda s: order.index(s) if s in order else 99)


def _merge_adjacent_same_summary(items: list[Item], win: list[dict[str, Any]]) -> list[Item]:
    pos = {m["id"]: i for i, m in enumerate(win)}
    merged: list[Item] = []
    for item in items:
        key = (item.type, re.sub(r"[\s.?!·,]+", "", item.summary).lower())
        cur_pos = [pos[e] for e in item.evidence_ids if e in pos]
        hit = None
        if len(key[1]) >= 3 and cur_pos:
            for prev in merged:
                prev_key = (prev.type, re.sub(r"[\s.?!·,]+", "", prev.summary).lower())
                prev_pos = [pos[e] for e in prev.evidence_ids if e in pos]
                if prev_key == key and prev_pos:
                    gap = max(min(cur_pos) - max(prev_pos), min(prev_pos) - max(cur_pos))
                    if gap <= 1:
                        hit = prev
                        break
        if hit is not None:
            hit.status = _merge_status(hit.status, item.status)
            hit.evidence_ids = sorted(set(hit.evidence_ids) | set(item.evidence_ids), key=lambda e: pos.get(e, e))
            if not hit.owner and item.owner:
                hit.owner = item.owner
            for target in item.target_users:
                if target not in hit.target_users:
                    hit.target_users.append(target)
        else:
            merged.append(item)
    return merged


def dedup_and_align(items: list[Item], win: list[dict[str, Any]]) -> list[Item]:
    seen: set[tuple[Any, ...]] = set()
    uniq: list[Item] = []
    for item in items:
        key = (item.type, item.status, tuple(sorted(item.evidence_ids)), item.summary.strip())
        if key not in seen and (item.type, tuple(sorted(item.evidence_ids))) not in {(k[0], k[2]) for k in seen if k[2]}:
            seen.add(key)
            uniq.append(item)

    uniq = _merge_adjacent_same_summary(uniq, win)
    # 같은 근거를 공유하는 결정과 할 일이 중복되면 결정 쪽만 남긴다.
    decided = {(it.status, tuple(sorted(it.evidence_ids))) for it in uniq if it.type == "decision" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.type == "task" and (it.status, tuple(sorted(it.evidence_ids))) in decided)]

    non_q_conf = {
        tuple(sorted(it.evidence_ids))
        for it in uniq
        if it.status == "확정" and it.type != "question" and it.evidence_ids
    }
    uniq = [
        it
        for it in uniq
        if not (it.status == "확정" and it.type == "question" and tuple(sorted(it.evidence_ids)) in non_q_conf)
    ]

    # 확정 항목 속 확정어 메시지 한 줄만 따로 떼어 미결 항목으로 중복 생성된 경우를 걸러낸다.
    by_id = {m["id"]: m for m in win}
    confirmed_word_ids = {
        e
        for it in uniq
        if it.status == "확정"
        for e in it.evidence_ids
        if e in by_id and CONFIRM_WORD.search(by_id[e]["text"])
    }
    uniq = [
        it
        for it in uniq
        if not (
            len(it.evidence_ids) == 1
            and it.status == "미결"
            and not it.target_users
            and it.evidence_ids[0] in confirmed_word_ids
        )
    ]

    for it in uniq:
        it.summary = align_summary(it.summary, it.status)
    return uniq
