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


# Patterns for status rules R4-R9. Label guide: tie=미결, only uncertain replies=미결, hedge reply=확인 필요, explicit postponement=보류, explicit acceptance=확정
TIE = re.compile(r"(?<![\d:])(\d+)\s*[:\-–]\s*\1(?![\d:])|\btied?\b|동률|同数|引き分け|平票|打平", re.I)
UNCERTAIN = re.compile(r"たぶん|多分|かも|\bmaybe\b|\bprobably\b|\bperhaps\b|\bI guess\b|아마|也许|大概|可能", re.I)
# zh: bare 确定 also means 'are you sure?', so only the settled forms count
CONFIRM_WORD = re.compile(r"확정|confirmed|\bagreed\b|決定|確定|決まり|确定了|定了|就这么定|决定了", re.I)
# zh: 再说吧 after a time word (以后/回头/改天/下次/晚点再说吧) is a postponement, not a hedge
HEDGE_REPLY = re.compile(r"検討(?:します|しておきます|させて)|善処します|考えておきます|we'?ll see|let me think|i'?ll think about|생각해 ?볼게|검토해 ?볼게"
                         r"|考虑(?:一下|考虑|看看|的)|研究(?:一下|研究)|再看看|(?<![后头天次点])再说吧|看情况", re.I)
POSTPONE = re.compile(r"circle back|(?:decide|talk|discuss)\w* (?:\w+ )?later|나중에 (?:정|얘기|다시)|다음에 다시|[월화수목금토일]요일에 다시|改めて|後で決め"
                      r"|(?:以后|回头|改天|下次|晚点)再(?:说|定|决定|讨论|聊)|周[一二三四五六日天]再", re.I)
SOCIAL = re.compile(r"밥|ご飯|飯|coffee|drinks?\b|lunch|dinner|吃饭|吃个饭|喝咖啡|喝一杯|喝酒", re.I)  # social chit-chat ('let's grab a meal sometime') is not an item
# zh: 我来 but not 我来不了 (can't come); 我会 but not 我会考虑 (hedge)
COMMIT = re.compile(r"\bI'?ll\b|\bI will\b|할게|하겠습니다|やります|まとめます|送ります|予約します|確認します|担当します"
                    r"|我来(?!不)|我会(?!考虑)|交给我|我负责|没问题", re.I)


def chit(t):
    """Social chit-chat: a hedge plus a meal/coffee word, unless it is an explicit postponement (circle back)."""
    return bool(HEDGE.search(t) and SOCIAL.search(t) and not POSTPONE.search(t))


def card_rules(items, win):
    """Apply the label guide deterministically to LLM items and recover hedge replies and postponements the LLM buried.
    Mutates items in place (may append items) and returns a log."""
    pos = {m["id"]: i for i, m in enumerate(win)}
    by_id = {m["id"]: m for m in win}
    log = []

    def ev_msgs(it):
        return sorted((by_id[e] for e in it.evidence_ids if e in by_id), key=lambda m: pos[m["id"]])

    for n, it in enumerate(items):
        confirmed_word = any(CONFIRM_WORD.search(m["text"]) for m in ev_msgs(it))
        hedged = [m["id"] for m in ev_msgs(it) if HEDGE_REPLY.search(m["text"])]
        # R6b a 확정 item whose evidence holds a hedge reply and no explicit confirm word -> 확인 필요
        if it.status == "확정" and hedged and not confirmed_word:
            log.append(f"R6 item{n}: 확정 근거에 완곡한 답 -> 확인 필요")
            it.status = "확인 필요"
        # R9 drop chit-chat from any evidence, and hedge replies from explicitly confirmed items
        drop = {m["id"] for m in ev_msgs(it) if chit(m["text"])}
        if it.status == "확정":
            drop |= set(hedged)
        if drop and set(it.evidence_ids) - drop:
            log.append(f"R9 item{n}: 근거에서 {sorted(drop)} 뺌")
            it.evidence_ids = [e for e in it.evidence_ids if e not in drop]
        ms = ev_msgs(it)
        if not ms:
            continue
        # R4 tie without an explicit confirm word -> 미결 (not 보류/확정)
        if it.status in ("보류", "확정") and not confirmed_word and any(TIE.search(m["text"]) for m in ms):
            log.append(f"R4 item{n}: 동률 표현 -> {it.status} -> 미결")
            it.status = "미결"
        # R5 only uncertain replies ('maybe') and no explicit confirm word -> 미결
        elif it.status == "확정" and it.type != "task" and not confirmed_word and any(UNCERTAIN.search(m["text"]) for m in ms[1:]):
            log.append(f"R5 item{n}: 불확실한 반응뿐 -> 미결")
            it.status = "미결"
        # R8 the person asked explicitly accepts -> task 확정
        if it.status != "확정" and it.type in ("question", "task"):
            asker = ms[0]["user"]
            ok = next((m for m in ms[1:] if m["user"] != asker and COMMIT.search(m["text"]) and not HEDGE_REPLY.search(m["text"])), None)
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
                prev = win[i - 1] if i else None
                asked = prev is not None and m["user"].lower() in prev["text"].lower() and ASKING.search(prev["text"])
                items.append(Item(type="task" if asked else "decision", summary=f"{m['user']}의 완곡한 답: “{m['text'][:50]}”", status="확인 필요",
                                  owner=m["user"] if asked else None, target_users=[],
                                  evidence_ids=[prev["id"], m["id"]] if asked else [m["id"]], confidence=1.0))
                log.append(f"R6 #{m['id']}: 완곡한 답을 '확인 필요' 항목으로 추가")
        # R7 explicit postponement not covered by any item -> add a 보류 item
        elif POSTPONE.search(m["text"]) and not TIE.search(m["text"]) and not covered:
            items.append(Item(type="decision", summary=f"{m['user']}이(가) 미룬 일: “{m['text'][:50]}”", status="보류", owner=None, target_users=[],
                              evidence_ids=[m["id"]], confidence=1.0))
            log.append(f"R7 #{m['id']}: 연기 표현을 '보류' 항목으로 추가")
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
    out = []
    for rowid, uid, text, ts in rows:
        name = names.get(uid) or (f"참여자-{uid[-4:]}" if uid else "알 수 없음")
        body = text
        if prefix_mode:
            m = SPEAKER.match(text)
            if m and not m.group(2).startswith("//"):  # https://... 같은 주소는 발화자 표기가 아님
                name, body = m.group(1), m.group(2).strip()
        out.append({"id": rowid, "user": name, "user_id": uid, "text": body, "ts": ts, "lang": detect_lang(body)})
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
    rules_log = apply_rules(items, conv)  # R1 근거 없는 확정, R2 발화자 1명뿐인 결정·질문의 확정 -> 미결, R3 호칭 제거
    rules_log += card_rules(items, win)  # R4-R9: label guide (eval_data/README.md) applied deterministically
    seen, uniq = set(), []
    for it in items:  # 같은 항목 중복 제거
        key = (it.type, it.status, tuple(sorted(it.evidence_ids)), it.summary.strip())
        if key not in seen and (it.type, tuple(sorted(it.evidence_ids))) not in {(k[0], k[2]) for k in seen if k[2]}:
            seen.add(key)
            uniq.append(it)
    decided = {(it.status, tuple(sorted(it.evidence_ids))) for it in uniq if it.type == "decision" and it.evidence_ids}
    uniq = [it for it in uniq if not (it.type == "task" and (it.status, tuple(sorted(it.evidence_ids))) in decided)]  # 같은 근거의 결정과 할 일이 겹치면 결정만 남김
    return uniq, round(time.time() - t, 1), rules_log


def unanswered_to(win, viewer, lang):
    """규칙: 다른 사람의 메시지에 내 이름이 있고 질문·요청 표현이 있는데, 바로 뒤 3개 메시지 안에 내가 말하지 않았으면 '답하지 않은 질문'.
    (나중에 다른 주제로 말한 것은 답으로 보지 않는다. LINE의 답장(quote) 정보를 저장하면 더 정확해진다.)"""
    v = viewer.lower()
    out = []
    for i, m in enumerate(win):
        if m["user"] == viewer or v not in m["text"].lower() or not ASKING.search(m["text"]):
            continue
        reply = next((j for j in range(i + 1, min(i + 4, len(win))) if win[j]["user"] == viewer), None)
        # if another question to me came before my reply, the reply answers that later question
        if reply is not None and not any(x["user"] != viewer and v in x["text"].lower() and ASKING.search(x["text"]) for x in win[i + 1:reply]):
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
    buckets["to_me"].extend(rule_items)
    for it in items:
        if it.evidence_ids and set(it.evidence_ids) <= ruled:  # 규칙이 이미 잡은 질문은 LLM 쪽을 버림
            continue
        targets = [t.lower() for t in it.target_users]
        owner = (it.owner or "").lower()
        row = {"type": it.type, "status": STATUS_KEY.get(it.status, "open"), "text": it.summary, "source": "llm",
               "owner": it.owner, "targets": it.target_users, "evidence": it.evidence_ids}
        first = authors.get(min(it.evidence_ids)) if it.evidence_ids else None  # (발화자, 내용)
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
            t = re.sub(rf"\s?<\s?{i}\s?>\s?", lambda m: (" " if m.group(0).startswith(" ") else "") + name + (" " if m.group(0).endswith(" ") else ""), t)
        out.append(t)
    return out


def translate(texts, lang, names=(), context=()):
    """한국어 요약문을 보는 사람 언어로. 이름은 그대로 지킨다. 실패하면 원문 그대로 두고 표시한다."""
    if lang not in LANG_NAME or not texts:
        return texts, None
    n = len(texts)
    src, order = protect_names(texts, names)
    system = (f"너는 번역기다. 주어진 한국어 문장 목록을 {LANG_NAME[lang]}로 번역한다. <0>, <1> 같은 표시는 사람 이름이니 그대로 둔다. 숫자, 금액과 통화 단위(원, ウォン, won, 韩元)는 원문 그대로 둔다. "
              "확정·보류·미결·확인 필요 같은 상태를 바꾸지 마라. 확정된 내용을 추측이나 완곡한 표현으로 바꾸지 마라. 같은 개수, 같은 순서로 번역문만 넣는다."
              " 다음 단어는 반드시 이렇게 번역한다: " + ", ".join(f"{k} -> {v}" for k, v in GLOSSARY[lang].items()) + ".")
    payload = src
    if context:  # 대화에 실제로 나온 그 언어 문장을 용어집처럼 준다 (뒤풀이 -> 打ち上げ)
        system += (" 아래는 이 대화에서 실제로 쓰인 " + LANG_NAME[lang] + " 문장들이다. 번역할 때 먼저 이 문장들에서 같은 뜻의 단어를 찾아 그대로 쓴다 "
                   "(한국어 단어를 그대로 남기지 말고 반드시 " + LANG_NAME[lang] + "로 쓴다). 참고 문장 자체는 출력하지 마라.\n참고 문장: " + json.dumps(list(context)[-20:], ensure_ascii=False))
    schema = {"type": "object", "properties": {"translations": {"type": "array", "items": {"type": "string"}, "minItems": n, "maxItems": n}},
              "required": ["translations"]}
    body = {"model": MODEL, "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            "format": schema, "stream": False, "think": False, "keep_alive": "2h",
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2048}}
    t, err = time.time(), None
    for _ in range(2):  # Ollama 실행기가 가끔 죽어서 한 번 더 시도
        try:
            r = requests.post(f"{HOST}/api/chat", json=body, timeout=120)
            r.raise_for_status()
            out = json.loads(r.json()["message"]["content"])["translations"]
            if len(out) != n:
                raise ValueError("count mismatch")
            return restore_names(out, order), round(time.time() - t, 1)
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3)
    return texts, f"번역 실패: {err}"


_EXTRACT_CACHE = {}


def cached_extract(win, parts):
    """같은 구간·참여자면 추출을 다시 하지 않는다 (사람마다 카드를 만들 때 LLM 추출은 한 번, 번역만 사람별)."""
    key = json.dumps([[(m["id"], m["user"], m["text"]) for m in win], parts, MODEL], ensure_ascii=False, sort_keys=True)
    if key not in _EXTRACT_CACHE:
        if len(_EXTRACT_CACHE) > 64:  # ponytail: 통째로 비움. 시연·PoC 규모에서는 충분
            _EXTRACT_CACHE.clear()
        _EXTRACT_CACHE[key] = extract(win, parts)
    return copy.deepcopy(_EXTRACT_CACHE[key])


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
    tr, t_translate = translate([it["text"] for it in flat], lang, list(parts), ctx)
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