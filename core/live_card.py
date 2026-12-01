"""LINE 그룹 대화에서 참여자별 다국어 요약 카드를 생성하는 파이프라인.

저장소에서 메시지를 읽어 대화 창을 고른 뒤, v3 프롬프트 구조화 추출과 결정적 규칙 엔진을 적용하고,
보는 사람 기준 섹션 분류와 이름 보호, 상태 반영 번역을 거쳐 개인화 카드를 구성한다.
"""
from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import time
from collections import Counter
from typing import Any, Mapping, Sequence

import requests

from core import extractor
from core.db_store import MessageStore
from core.extractor import SYSTEM_V3, Item, Result3, build_prompt, call_ollama
from core.rules import (
    ASKING,
    COMMIT,
    CONDITIONAL,
    CONFIRM_WORD,
    FILLER,
    HEDGE,
    HEDGE_REPLY,
    POSTPONE,
    REFUSAL,
    SOCIAL,
    TIE,
    UNCERTAIN,
    _merge_adjacent_same_summary,
    _trim_ok,
    align_summary,
    apply_rules,
    card_rules,
    chit,
    dedup_and_align,
    hedge_phrases,
)

MODEL: str = os.environ.get("CARD_MODEL", "qwen3:8b")
# localhost를 쓰면 Windows가 IPv6(::1)부터 시도해 지연이 발생하므로 127.0.0.1을 기본값으로 사용한다.
HOST: str = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
MAX_MESSAGES: int = 60
RECENT: int = 40

HANGUL = re.compile(r"[\uac00-\ud7a3]")
KANA = re.compile(r"[\u3040-\u30ff]")
KANJI = re.compile(r"[\u4e00-\u9fff]")
LATIN = re.compile(r"[A-Za-z]")
SPEAKER = re.compile(r"^\s*([^\s:\uff1a\[\]]{1,20})\s*[:\uff1a]\s*(\S.*)$", re.S)

STATUS_KEY: dict[str, str] = {"확정": "confirmed", "미결": "open", "보류": "hold", "확인 필요": "check"}
_KEY_TO_KO: dict[str, str] = {"confirmed": "확정", "open": "미결", "hold": "보류", "check": "확인 필요"}
LANG_NAME: dict[str, str] = {"ja": "일본어", "en": "영어", "zh": "중국어(간체)"}
UNANSWERED: dict[str, str] = {
    "ko": "{who}이(가) 나에게 물었는데 아직 답하지 않았어요: \u201c{text}\u201d",
    "ja": "{who}さんからの質問・依頼にまだ返事していません：\u300c{text}\u300d",
    "en": "{who} asked you something and you haven't replied yet: \u201c{text}\u201d",
    "zh": "{who}\u95ee\u4e86\u4f60\u95ee\u9898\u6216\u63d0\u4e86\u8bf7\u6c42\uff0c\u4f60\u8fd8\u6ca1\u6709\u56de\u590d\uff1a\u201c{text}\u201d",
}
GLOSSARY: dict[str, dict[str, str]] = {
    "ja": {"뒤풀이": "打ち上げ", "회식": "飲み会", "리허설": "リハーサル", "세미나실": "セミナー室", "발표 자료": "発表資料", "회비": "会費"},
    "en": {"뒤풀이": "after-party", "회식": "team dinner", "리허설": "rehearsal", "세미나실": "seminar room", "발표 자료": "presentation slides", "회비": "fee"},
    "zh": {"뒤풀이": "庆功宴", "회식": "聚餐", "리허설": "彩排", "세미나실": "研讨室", "발표 자료": "演示文稿", "회비": "会费"},
}

_EXTRACT_CACHE: dict[str, tuple[list[Item], float, list[str]]] = {}
_TRANSLATE_CACHE: dict[tuple[Any, ...], str] = {}


def detect_lang(text: str) -> str | None:
    """한글, 가나, 한자, 라틴 문자 빈도로 ko/ja/zh/en을 추정한다. 판단할 글자가 없으면 None."""
    h = len(HANGUL.findall(text))
    k = len(KANA.findall(text))
    c = len(KANJI.findall(text))
    lat = len(LATIN.findall(text))
    if h + k + c + lat == 0:
        return None
    # 가나 없이 한자만 있으면 zh로 보며, 참여자 대표 언어는 다수결로 결정되어 단발성 한자 일본어를 흡수한다.
    han = (k + c, "ja") if k else (c, "zh")
    return max((h, "ko"), han, (lat * 0.5, "en"))[1]


def load_rows(db: MessageStore | str | os.PathLike[str], group_id: str) -> list[tuple[Any, ...]]:
    """MessageStore 또는 SQLite 파일 경로에서 그룹 메시지를 시간순으로 읽는다."""
    if isinstance(db, MessageStore):
        return db.load_rows(group_id)
    con = sqlite3.connect(os.fspath(db))
    try:
        cols = {r[1] for r in con.execute("PRAGMA table_info(messages)").fetchall()}
        if {"message_id", "quoted_message_id"} <= cols:
            return con.execute(
                "SELECT rowid, user_id, text, ts, message_id, quoted_message_id "
                "FROM messages WHERE group_id=? ORDER BY ts, rowid",
                (group_id,),
            ).fetchall()
        return con.execute(
            "SELECT rowid, user_id, text, ts FROM messages WHERE group_id=? ORDER BY ts, rowid",
            (group_id,),
        ).fetchall()
    finally:
        con.close()


def groups_for_user(db: MessageStore | str | os.PathLike[str], user_id: str) -> list[str]:
    """MessageStore 또는 SQLite 파일 경로에서 사용자가 발화한 그룹 ID 목록을 최신순으로 반환한다."""
    if isinstance(db, MessageStore):
        return db.groups_for_user(user_id)
    con = sqlite3.connect(os.fspath(db))
    try:
        rows = con.execute(
            "SELECT group_id, MAX(ts) FROM messages WHERE user_id=? AND group_id IS NOT NULL "
            "GROUP BY group_id ORDER BY 2 DESC",
            (user_id,),
        ).fetchall()
        return [g for g, _ in rows]
    finally:
        con.close()


def build_messages(
    rows: Sequence[tuple[Any, ...]],
    names: Mapping[str, str],
    prefix_mode: bool = False,
) -> list[dict[str, Any]]:
    """DB 레코드 행을 정규화된 메시지 딕셔너리 목록(reply_to 해석 포함)으로 변환한다."""
    mid_to_id: dict[str, int] = {}
    for row in rows:
        if len(row) >= 5 and row[4]:
            mid_to_id[row[4]] = row[0]

    messages: list[dict[str, Any]] = []
    for row in rows:
        rowid, uid, text, ts = row[:4]
        qmid = row[5] if len(row) >= 6 else None
        name = names.get(uid) or (f"참여자-{uid[-4:]}" if uid else "알 수 없음")
        body = text
        if prefix_mode:
            match = SPEAKER.match(text)
            if match and not match.group(2).startswith("//"):
                name, body = match.group(1), match.group(2).strip()
        msg: dict[str, Any] = {
            "id": rowid,
            "user": name,
            "user_id": uid,
            "text": body,
            "ts": ts,
            "lang": detect_lang(body),
        }
        if qmid and qmid in mid_to_id:
            msg["reply_to"] = mid_to_id[qmid]
        messages.append(msg)
    return messages


def participants(msgs: Sequence[dict[str, Any]]) -> dict[str, str]:
    """메시지 목록에서 각 참여자의 대표 언어를 다수결로 추정한다."""
    langs: dict[str, Counter[str]] = {}
    for m in msgs:
        counter = langs.setdefault(m["user"], Counter())
        if m["lang"]:
            counter[m["lang"]] += 1
    return {u: (c.most_common(1)[0][0] if c else "ko") for u, c in langs.items()}


def select_window(
    msgs: list[dict[str, Any]],
    viewer: str,
    last_opened_ts: float | None = None,
    mode: str = "away",
) -> tuple[list[dict[str, Any]], str]:
    """카드 생성 대상 메시지 구간과 기준(last_opened, last_spoke, recent)을 고른다."""
    if mode == "away":
        if last_opened_ts:
            since: float | None = last_opened_ts
            basis = "last_opened"
        else:
            own = [m["ts"] for m in msgs if m["user"] == viewer]
            since, basis = (max(own), "last_spoke") if own else (None, "recent")
        win = [m for m in msgs if since is not None and m["ts"] > since]
        if len(win) >= 3:
            return win[-MAX_MESSAGES:], basis
    return msgs[-RECENT:], "recent"


def extract(
    win: list[dict[str, Any]],
    parts: Mapping[str, str] | Sequence[str],
    seed: int = 0,
    temperature: float = 0,
    raw_out: list[str] | None = None,
) -> tuple[list[Item], float, list[str]]:
    """대화 창에서 v3 프롬프트 구조화 추출 + R1~R13 규칙 + 중복 제거를 수행한다."""
    conv = {
        "participants": parts,
        "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win],
    }
    t0 = time.time()
    raw, _, _ = call_ollama(MODEL, SYSTEM_V3, build_prompt(conv), HOST, seed, Result3, temperature)
    if raw_out is not None:
        raw_out.append(raw)
    items = [Item(**it.model_dump()) for it in Result3.model_validate_json(raw).items]
    valid_ids = {m["id"] for m in win}
    for it in items:
        it.evidence_ids = [e for e in it.evidence_ids if e in valid_ids]
    rules_log = apply_rules(items, conv)
    rules_log += card_rules(items, win)
    uniq = dedup_and_align(items, win)
    return uniq, round(time.time() - t0, 1), rules_log


def unanswered_to(win: list[dict[str, Any]], viewer: str, lang: str) -> list[dict[str, Any]]:
    """나에게 향한 질문이나 요청(이름 언급 또는 인용 답장) 중 아직 답하지 않은 항목을 규칙으로 탐지한다."""
    viewer_l = viewer.lower()
    by_id = {m["id"]: m for m in win}

    def directed_to_me(msg: dict[str, Any]) -> bool:
        if msg["user"] == viewer or not ASKING.search(msg["text"]):
            return False
        if viewer_l in msg["text"].lower():
            return True
        rt = msg.get("reply_to")
        return rt in by_id and by_id[rt]["user"] == viewer

    out: list[dict[str, Any]] = []
    for i, msg in enumerate(win):
        if not directed_to_me(msg):
            continue
        if any(x["user"] == viewer and x.get("reply_to") == msg["id"] for x in win[i + 1:]):
            continue
        reply_idx = next(
            (
                j
                for j in range(i + 1, min(i + 4, len(win)))
                if win[j]["user"] == viewer and win[j].get("reply_to") in (None, msg["id"])
            ),
            None,
        )
        if reply_idx is not None and not any(directed_to_me(x) for x in win[i + 1:reply_idx]):
            continue
        text = msg["text"] if len(msg["text"]) <= 60 else msg["text"][:57] + "..."
        out.append(
            {
                "type": "question",
                "status": "open",
                "source": "rule",
                "owner": None,
                "targets": [viewer],
                "evidence": [msg["id"]],
                "text": UNANSWERED.get(lang, UNANSWERED["en"]).format(who=msg["user"], text=text),
            }
        )
    return out


def personalize(
    items: Sequence[Item],
    viewer: str,
    rule_items: Sequence[dict[str, Any]] = (),
    authors: Mapping[int, tuple[str, str]] | None = None,
) -> list[dict[str, Any]]:
    """추출 항목을 보는 사람 기준 6개 섹션(to_me, my_tasks, my_asks, open, decided, hold)으로 분류한다."""
    viewer_l = viewer.lower()
    authors_map = authors or {}
    buckets: dict[str, list[dict[str, Any]]] = {
        k: [] for k in ("to_me", "my_tasks", "my_asks", "open", "decided", "hold")
    }
    ruled = {e for r in rule_items for e in r["evidence"]}
    rule_targets: dict[int, set[str]] = {}
    for r in rule_items:
        for e in r["evidence"]:
            rule_targets.setdefault(e, set()).update(t.lower() for t in r.get("targets", []))
    buckets["to_me"].extend(rule_items)

    for it in items:
        ev = list(it.evidence_ids)
        is_ruled_q = (
            it.type == "question"
            and bool(ev)
            and min(ev) in rule_targets
            and (not it.target_users or any(t.lower() in rule_targets[min(ev)] for t in it.target_users))
        )
        if (ev and set(ev) <= ruled) or is_ruled_q:
            continue
        if len(ev) >= 4 and (ruled & set(ev)):
            rem = [e for e in ev if e == min(ev) or e not in ruled]
            if rem and (
                not authors_map
                or not (
                    it.status == "확정"
                    and it.type in ("decision", "question")
                    and len({authors_map[e][0] for e in rem if e in authors_map}) < 2
                )
            ):
                ev = rem

        targets = [t.lower() for t in it.target_users]
        owner = (it.owner or "").lower()
        row: dict[str, Any] = {
            "type": it.type,
            "status": STATUS_KEY.get(it.status, "open"),
            "text": it.summary,
            "source": "llm",
            "owner": it.owner,
            "targets": it.target_users,
            "evidence": ev,
        }
        first = authors_map.get(min(ev)) if ev else None
        if it.status != "확정" and owner != viewer_l and first and first[0].lower() == viewer_l and ASKING.search(first[1]):
            buckets["my_asks"].append(row)
        elif viewer_l in targets and owner != viewer_l:
            buckets["to_me"].append(row)
        elif it.type == "task" and owner == viewer_l:
            buckets["my_tasks"].append(row)
        elif it.status == "확정":
            buckets["decided"].append(row)
        elif it.status == "보류":
            buckets["hold"].append(row)
        else:
            buckets["open"].append(row)

    for k in ("open", "to_me", "my_asks"):
        buckets[k].sort(key=lambda r: r["status"] != "check")
    return [{"key": k, "items": rows} for k, rows in buckets.items() if rows]


def protect_names(texts: Sequence[str], names: Sequence[str]) -> tuple[list[str], list[str]]:
    """번역 과정에서 사람 이름이 음차되거나 훼손되지 않도록 <0>, <1> 자리표시자로 치환한다."""
    order = sorted({x for x in names if x}, key=len, reverse=True)
    out: list[str] = []
    for text in texts:
        replaced = text
        for i, name in enumerate(order):
            replaced = replaced.replace(name, f"<{i}>")
        out.append(replaced)
    return out, order


def restore_names(texts: Sequence[str], order: Sequence[str]) -> list[str]:
    """전각 꺾쇠(＜0＞)까지 포함해 자리표시자를 원래 참여자 이름으로 복원한다."""
    out: list[str] = []
    for text in texts:
        restored = text
        for i, name in enumerate(order):
            restored = re.sub(
                rf"\s?[<＜]\s?{i}\s?[>＞]\s?",
                lambda m, nm=name: (" " if m.group(0).startswith(" ") else "")
                + nm
                + (" " if m.group(0).endswith(" ") else ""),
                restored,
            )
        out.append(restored)
    return out


def _build_translation_prompt(
    src: Sequence[str],
    lang: str,
    context: Sequence[str],
    statuses: Sequence[str] | None,
) -> tuple[str, Any]:
    system = (
        f"너는 번역기다. 주어진 한국어 문장 목록을 {LANG_NAME[lang]}로 번역한다. "
        "<0>, <1> 같은 표시는 사람 이름이니 그대로 둔다. "
        "숫자, 금액과 통화 단위(원, ウォン, won, 韩元)는 원문 그대로 둔다. "
        "확정·보류·미결·확인 필요 같은 상태를 바꾸지 마라. "
        "확정된 내용을 추측이나 완곡한 표현으로 바꾸지 마라. 같은 개수, 같은 순서로 번역문만 넣는다. "
        "다음 단어는 반드시 이렇게 번역한다: "
        + ", ".join(f"{k} -> {v}" for k, v in GLOSSARY[lang].items())
        + "."
    )
    if statuses is not None:
        ko_statuses = [_KEY_TO_KO.get(s, s) for s in statuses]
        system += (
            " 각 항목의 status를 반드시 반영한다. status가 '미결'·'확인 필요'·'보류'인 항목은 절대 완료된 과거형"
            "(예: sent, secured, booked, decided, completed, 完了, 済み, 已完成, 已确定)으로 번역하지 말고, "
            "명사구나 미완료·요청·논의 표현(예: 'Slide template request', 'Securing projector cable', 'テンプレート送信依頼')으로 번역한다. "
            "status가 '확정'인 항목만 확정·완료 표현을 쓸 수 있다. 출력에는 status 단어를 붙이지 말고 번역문만 넣는다."
        )
        payload: Any = [{"status": s, "text": t} for s, t in zip(ko_statuses, src)]
    else:
        payload = list(src)
    if context:
        system += (
            " 아래는 이 대화에서 실제로 쓰인 "
            + LANG_NAME[lang]
            + " 문장들이다. 번역할 때 먼저 이 문장들에서 같은 뜻의 단어를 찾아 그대로 쓴다 "
            "(한국어 단어를 그대로 남기지 말고 반드시 "
            + LANG_NAME[lang]
            + "로 쓴다). 참고 문장 자체는 출력하지 마라.\n참고 문장: "
            + json.dumps(list(context)[-20:], ensure_ascii=False)
        )
    return system, payload


def translate(
    texts: Sequence[str],
    lang: str,
    names: Sequence[str] = (),
    context: Sequence[str] = (),
    statuses: Sequence[str] | None = None,
) -> tuple[list[str], float | str | None]:
    """한국어 요약문을 보는 사람 언어로 번역한다(이름 보호, 용어집, 문맥, 상태 보존 포함)."""
    if lang not in LANG_NAME or not texts:
        return list(texts), None
    n = len(texts)
    src, order = protect_names(texts, names)
    system, payload = _build_translation_prompt(src, lang, context, statuses)
    schema = {
        "type": "object",
        "properties": {
            "translations": {"type": "array", "items": {"type": "string"}, "minItems": n, "maxItems": n}
        },
        "required": ["translations"],
    }
    body: dict[str, Any] = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        "format": schema,
        "stream": False,
        "keep_alive": extractor.KEEP_ALIVE,
        "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2048},
    }
    if MODEL not in extractor._NO_THINK_MODELS:
        body["think"] = False

    t0 = time.time()
    last_err: Exception | None = None
    for _ in range(3):
        try:
            resp = requests.post(f"{HOST}/api/chat", json=body, timeout=max(120, extractor.TIMEOUT))
            if (
                resp.status_code == 400
                and "think" in body
                and "think" in (getattr(resp, "text", "") or "").lower()
            ):
                extractor._NO_THINK_MODELS.add(MODEL)
                body.pop("think", None)
                resp = requests.post(f"{HOST}/api/chat", json=body, timeout=max(120, extractor.TIMEOUT))
            resp.raise_for_status()
            out = json.loads(resp.json()["message"]["content"])["translations"]
            if len(out) != n:
                raise ValueError(f"count mismatch ({len(out)} != {n})")
            return restore_names(out, order), round(time.time() - t0, 1)
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(3)
    return list(texts), f"번역 실패: {last_err}"


def cached_extract(
    win: list[dict[str, Any]],
    parts: Mapping[str, str],
) -> tuple[list[Item], float, list[str]]:
    """같은 대화 구간과 참여자 조합이면 LLM 추출을 1회만 수행하고 결과를 재사용한다."""
    key = json.dumps(
        [[(m["id"], m["user"], m["text"], m.get("reply_to")) for m in win], parts, MODEL],
        ensure_ascii=False,
        sort_keys=True,
    )
    if key not in _EXTRACT_CACHE:
        if len(_EXTRACT_CACHE) > 64:
            _EXTRACT_CACHE.clear()
        _EXTRACT_CACHE[key] = extract(win, parts)
    return copy.deepcopy(_EXTRACT_CACHE[key])


def cached_translate(
    texts: Sequence[str],
    lang: str,
    names: Sequence[str] = (),
    context: Sequence[str] = (),
    statuses: Sequence[str] | None = None,
) -> tuple[list[str], float | str | None]:
    """같은 언어, 문맥, 상태 조합의 항목 번역을 캐시해 동일 언어 참여자 간 문구를 일치시킨다."""
    if lang not in LANG_NAME or not texts:
        return list(texts), None
    st_list: list[str | None] = list(statuses) if statuses is not None else [None] * len(texts)
    base_key = (lang, tuple(sorted({x for x in names if x})), tuple(list(context)[-20:]), MODEL)
    out: list[str | None] = [None] * len(texts)
    miss_idx: list[int] = []
    miss_texts: list[str] = []
    miss_st: list[str | None] = []
    for i, (txt, st) in enumerate(zip(texts, st_list)):
        cache_key = (base_key, txt, st)
        if cache_key in _TRANSLATE_CACHE:
            out[i] = _TRANSLATE_CACHE[cache_key]
        else:
            miss_idx.append(i)
            miss_texts.append(txt)
            miss_st.append(st)
    if not miss_idx:
        return [x for x in out if x is not None], 0.0

    tr_miss, sec_or_err = translate(
        miss_texts,
        lang,
        names,
        context,
        statuses=[s for s in miss_st if s is not None] if statuses is not None else None,
    )
    if isinstance(sec_or_err, str):
        for i, txt in zip(miss_idx, tr_miss):
            out[i] = txt
        return [x or "" for x in out], sec_or_err
    if len(_TRANSLATE_CACHE) > 512:
        _TRANSLATE_CACHE.clear()
    for i, src_txt, st, dst_txt in zip(miss_idx, miss_texts, miss_st, tr_miss):
        out[i] = dst_txt
        _TRANSLATE_CACHE[(base_key, src_txt, st)] = dst_txt
    return [x or "" for x in out], sec_or_err


def clear_caches() -> None:
    """추출 및 번역 인메모리 캐시를 모두 비운다."""
    _EXTRACT_CACHE.clear()
    _TRANSLATE_CACHE.clear()


def make_card(
    db: MessageStore | str | os.PathLike[str],
    group_id: str,
    viewer: str,
    names: Mapping[str, str],
    lang: str | None = None,
    last_opened_ts: float | None = None,
    mode: str = "away",
    prefix_mode: bool = False,
) -> dict[str, Any]:
    """특정 그룹과 보는 사람에 맞춘 최종 다국어 요약 카드를 생성한다."""
    msgs = build_messages(load_rows(db, group_id), names, prefix_mode)
    parts = participants(msgs)
    if lang is None:
        lang = parts.get(viewer, "ko")
    win, basis = select_window(msgs, viewer, last_opened_ts, mode)
    win_users = {m["user"] for m in win}
    win_parts = {u: l for u, l in parts.items() if u in win_users or u == viewer}
    items, t_extract, rules_log = cached_extract(win, win_parts)
    rule_items = unanswered_to(win, viewer, lang)
    authors = {m["id"]: (m["user"], m["text"]) for m in win}
    sections = personalize(items, viewer, rule_items, authors)

    flat = [it for sec in sections for it in sec["items"] if it.get("source") == "llm"]
    ctx = [m["text"] for m in win if m["lang"] == lang]
    tr, t_translate = cached_translate(
        [it["text"] for it in flat],
        lang,
        list(parts),
        ctx,
        statuses=[it["status"] for it in flat],
    )
    for it, text in zip(flat, tr):
        it["text"] = text

    used = {e for sec in sections for it in sec["items"] for e in it["evidence"]}
    return {
        "viewer": viewer,
        "lang": lang,
        "basis": basis,
        "mode": mode,
        "prefix_mode": prefix_mode,
        "window": {
            "count": len(win),
            "from_ts": win[0]["ts"] if win else None,
            "to_ts": win[-1]["ts"] if win else None,
        },
        "total_messages": len(msgs),
        "participants": parts,
        "sections": sections,
        "messages": {
            m["id"]: {"user": m["user"], "lang": m["lang"], "text": m["text"]}
            for m in win
            if m["id"] in used
        },
        "rules_log": rules_log,
        "rule_items": len(rule_items),
        "items_ko": [it.model_dump() for it in items],
        "model": MODEL,
        "seconds": {
            "extract": t_extract,
            "translate": t_translate if isinstance(t_translate, float) else None,
        },
        "warning": t_translate if isinstance(t_translate, str) else None,
        "created_at": time.time(),
    }


__all__ = [
    "ASKING",
    "COMMIT",
    "CONDITIONAL",
    "CONFIRM_WORD",
    "FILLER",
    "GLOSSARY",
    "HANGUL",
    "HEDGE",
    "HEDGE_REPLY",
    "HOST",
    "Item",
    "KANA",
    "KANJI",
    "LANG_NAME",
    "LATIN",
    "MAX_MESSAGES",
    "MODEL",
    "POSTPONE",
    "RECENT",
    "REFUSAL",
    "Result3",
    "SOCIAL",
    "SPEAKER",
    "STATUS_KEY",
    "SYSTEM_V3",
    "TIE",
    "UNANSWERED",
    "UNCERTAIN",
    "_EXTRACT_CACHE",
    "_TRANSLATE_CACHE",
    "_merge_adjacent_same_summary",
    "_trim_ok",
    "align_summary",
    "apply_rules",
    "build_messages",
    "build_prompt",
    "cached_extract",
    "cached_translate",
    "call_ollama",
    "card_rules",
    "chit",
    "clear_caches",
    "dedup_and_align",
    "detect_lang",
    "extract",
    "extractor",
    "groups_for_user",
    "hedge_phrases",
    "load_rows",
    "make_card",
    "participants",
    "personalize",
    "protect_names",
    "restore_names",
    "select_window",
    "translate",
    "unanswered_to",
]
