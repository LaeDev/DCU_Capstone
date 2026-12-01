"""번역 방식 비교 실험 도구 (계획서 7·8주) — 번역→요약(A) / 요약→번역(B, CORE 현재 방식) / 바로 내 언어로 요약(C).

4개 목표 언어(ko/ja/en/zh)에 대해 4조건을 같은 대화·seed로 비교한다:
  A_tr_then_ext : 대화 전체를 목표 언어로 번역 -> 번역된 대화에서 추출·규칙 적용
  B_ext_then_tr : 원문에서 1회 추출·규칙 적용 -> 요약문만 목표 언어로 번역(이름 보호·용어집·문맥·상태 반영, CORE 방식)
  B0_plain_tr   : B와 같은 추출 결과를 쓰되, 단순 번역(이름 보호·용어집·문맥·상태 반영 없음) — 번역 안전장치 절제 실험
  C_direct_lang : 원문 다국어 대화에서 바로 목표 언어 summary로 추출·규칙 적용

측정 지표 (언어별):
  status_acc, critical_mislabel, hedge_confirmed, recall, person_acc,
  status_flip_rate(한국어 기준 추출 대비 상태 뒤집힘 비율),
  lang_match_rate(목표 언어 일치율), name_kept_rate(이름·자리표시자 보존율),
  currency_ok_rate(원/엔 통화 오변환 없음), no_past_flip_rate(비확정 항목의 완료형 오역 없음), seconds.

실행 예 (저장소 폴더에서)
  python -X utf8 -m eval_tools.run_translate_eval --files data/sample_conversation.json data/heldout_conversation.json --langs ko,ja,en,zh --seeds 1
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

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

import requests  # noqa: E402
from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402
from core.extractor import Item, Result3, SYSTEM_V3, build_prompt, call_ollama, evaluate  # noqa: E402
from core.rules import apply_rules  # noqa: E402
from eval_tools import run_eval as RE  # noqa: E402
from eval_tools.common import load, save  # noqa: E402

MODES = ("A_tr_then_ext", "B_ext_then_tr", "B0_plain_tr", "C_direct_lang")
LANG_LABEL = {"ko": "한국어", "ja": "일본어", "en": "영어", "zh": "중국어(간체)"}
PAST_SETTLED = {
    "en": re.compile(r"(?<!not\s)(?<!n't\s)\b(?:confirmed|decided|sent|secured|completed|booked|finalized|resolved|settled)\b", re.I),
    "ja": re.compile(r"(?:確定(?!して(?:いま)?せん|でない)|決定(?:しまし|済み|済|され(?!ません|ない|なかっ))|完了|送信済み|確保済み|予約済み)"),
    "zh": re.compile(r"(?:已确定|已决定|已完成|已发送|已预订|确定了)"),
    "ko": re.compile(r"(?:확정되었|확정됐|확정됨|결정되었|결정됐|결정됨)"),
}
WON_SRC = re.compile(r"만\s*원|won|ウォン|韩元", re.I)
YEN_WRONG = re.compile(r"万円|(?<![ウォン])円(?!建て)")


def system_for_lang(lang):
    if lang == "ko":
        return SYSTEM_V3
    return SYSTEM_V3.replace(
        "summary는 한국어 한 문장.",
        f"summary는 반드시 {LANG_LABEL[lang]}로 쓴다(한국어로 쓰지 마라). 단, status 값('확정','보류','미결','확인 필요')은 스키마 그대로 한국어로 유지한다.",
    )


def translate_messages(msgs, lang, chat_fn=None):
    """Mode A용: 대화 메시지 전체를 목표 언어로 옮긴다(id·발화자는 유지)."""
    texts = [m["text"] for m in msgs]
    n = len(texts)
    system = (f"너는 메신저 번역기다. 주어진 그룹 채팅 메시지 목록을 모두 {LANG_LABEL[lang]}로 자연스럽게 번역한다. "
              "메시지 개수와 순서를 그대로 유지해 JSON 배열 translations에 번역문만 넣는다.")
    schema = {"type": "object", "properties": {"translations": {"type": "array", "items": {"type": "string"}, "minItems": n, "maxItems": n}},
              "required": ["translations"]}
    body = {"model": L.MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(texts, ensure_ascii=False)}],
            "format": schema, "stream": False, "keep_alive": E.KEEP_ALIVE,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 4096}}
    if L.MODEL not in E._NO_THINK_MODELS:
        body["think"] = False
    t0 = time.time()
    if chat_fn is not None:
        out = chat_fn("translate_msgs", body, lang)
    else:
        err = None
        out = None
        for _ in range(3):
            try:
                r = requests.post(f"{L.HOST}/api/chat", json=body, timeout=180)
                if r.status_code == 400 and "think" in body and "think" in (getattr(r, "text", "") or "").lower():
                    E._NO_THINK_MODELS.add(L.MODEL)
                    body.pop("think", None)
                    r = requests.post(f"{L.HOST}/api/chat", json=body, timeout=180)
                r.raise_for_status()
                out = json.loads(r.json()["message"]["content"])["translations"]
                if len(out) != n:
                    raise ValueError(f"count mismatch {len(out)} != {n}")
                break
            except Exception as e:  # noqa: BLE001
                err = e
                time.sleep(3)
        if out is None:
            raise RuntimeError(f"메시지 번역 실패: {err}")
    tr_msgs = [{**m, "text": t} for m, t in zip(msgs, out)]
    return tr_msgs, round(time.time() - t0, 2)


def translate_plain(texts, lang, chat_fn=None):
    """Mode B0용: 이름 보호·용어집·대화 문맥·상태 반영 없는 단순 번역."""
    if lang == "ko" or not texts:
        return list(texts), 0.0
    n = len(texts)
    system = f"Translate the following Korean sentences into {LANG_LABEL[lang]}. Return JSON with key 'translations' of exact length {n}."
    schema = {"type": "object", "properties": {"translations": {"type": "array", "items": {"type": "string"}, "minItems": n, "maxItems": n}},
              "required": ["translations"]}
    body = {"model": L.MODEL,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(texts, ensure_ascii=False)}],
            "format": schema, "stream": False, "keep_alive": E.KEEP_ALIVE,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 2048}}
    if L.MODEL not in E._NO_THINK_MODELS:
        body["think"] = False
    t0 = time.time()
    if chat_fn is not None:
        out = chat_fn("translate_plain", body, lang)
        return out, round(time.time() - t0, 2)
    for _ in range(2):
        try:
            r = requests.post(f"{L.HOST}/api/chat", json=body, timeout=120)
            if r.status_code == 400 and "think" in body and "think" in (getattr(r, "text", "") or "").lower():
                E._NO_THINK_MODELS.add(L.MODEL)
                body.pop("think", None)
                r = requests.post(f"{L.HOST}/api/chat", json=body, timeout=120)
            r.raise_for_status()
            out = json.loads(r.json()["message"]["content"])["translations"]
            if len(out) == n:
                return out, round(time.time() - t0, 2)
        except Exception:  # noqa: BLE001
            time.sleep(3)
    return list(texts), round(time.time() - t0, 2)


from pydantic import ValidationError  # noqa: E402


def _extract_with_system(win, parts, system, seed, temperature, llm_call=None):
    conv = {"participants": parts, "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}
    t0 = time.time()
    raw, res, last_err = None, None, None
    for attempt in range(2):
        if llm_call is not None:
            raw, _, _ = llm_call(system, build_prompt(conv), seed + attempt * 100, temperature)
        else:
            raw, _, _ = call_ollama(L.MODEL, system, build_prompt(conv), L.HOST, seed + attempt * 100, Result3, temperature)
        try:
            res = Result3.model_validate_json(raw)
            break
        except ValidationError as e:
            last_err = str(e)[:300]
            if llm_call is not None:
                break
    if res is None:
        return None, raw, round(time.time() - t0, 2), last_err
    items = [Item(**it.model_dump()) for it in res.items]
    ids = {m["id"] for m in win}
    for it in items:
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    apply_rules(items, conv)
    L.card_rules(items, win)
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
    if system == SYSTEM_V3:
        for it in uniq:
            it.summary = L.align_summary(it.summary, it.status)
    return uniq, raw, round(time.time() - t0, 2), None


def _is_rule_summary(text):
    return "“" in text or "「" in text


def _strip_names(text, names):
    out = text
    for name in sorted({n for n in names if n}, key=len, reverse=True):
        out = out.replace(name, "")
    return out


def _lang_ok(text, lang, names):
    """목표 언어 일치 여부(참여자 이름 제외). 일본어 한자 명사구(예: 登録様式提出)는 한글 누출이 없으면 허용."""
    cleaned = _strip_names(text, names)
    det = L.detect_lang(cleaned)
    if det is None:
        return None
    if det == lang:
        return True
    if lang == "ja" and det == "zh" and not L.HANGUL.search(cleaned):
        return True
    return False


def quality_metrics(items, conv, lang, ko_baseline_rows=None, tr_failed=False):
    """요약문 언어 일치율, 한글 누출 없음, 자리표시자 보존, 통화 보존, 비확정 완료형 없음, 기준 대비 상태 뒤집힘."""
    m = evaluate(items, conv)
    by_id = {x["id"]: x["text"] for x in conv["messages"]}
    parts = list(conv["participants"])

    llm_only = [it for it in items if not _is_rule_summary(it.summary)]
    lang_ok, lang_n = 0, 0
    no_ko_leak, no_ko_n = 0, 0
    for it in llm_only:
        ok = _lang_ok(it.summary, lang, parts)
        if ok is not None:
            lang_n += 1
            lang_ok += ok
        if lang != "ko":
            cleaned = _strip_names(it.summary, parts)
            if cleaned.strip():
                no_ko_n += 1
                no_ko_leak += (not L.HANGUL.search(cleaned))

    placeholder_bad = sum(1 for it in items if re.search(r"[<＜]\s*\d+\s*[>＞]", it.summary))

    # 통화 보존 (원문 근거에 '원/won/ウォン'이 있으면 일본어 출력이 '円/万円'으로 바뀌면 실패)
    cur_ok, cur_n = 0, 0
    for it in llm_only:
        ev_text = " ".join(by_id.get(e, "") for e in it.evidence_ids)
        if WON_SRC.search(ev_text) and re.search(r"\d", it.summary):
            cur_n += 1
            bad_yen = (lang == "ja" and bool(YEN_WRONG.search(it.summary)))
            cur_ok += (not bad_yen)

    # 비확정 항목이 완료/확정형 문장으로 뒤집히지 않았는지
    pat = PAST_SETTLED.get(lang)
    np_ok, np_n = 0, 0
    for it in llm_only:
        if it.status != "확정":
            np_n += 1
            np_ok += not (pat and pat.search(it.summary))

    # 한국어 기준 추출 대비 상태 뒤집힘 비율
    flip_rate = None
    if ko_baseline_rows is not None:
        flips = sum(1 for a, b in zip(ko_baseline_rows, m["rows"]) if a["pred_status"] != b["pred_status"])
        flip_rate = flips / len(ko_baseline_rows) if ko_baseline_rows else 0.0

    return {
        "status_acc": m["status_acc"],
        "critical_mislabel": m["critical_mislabel"],
        "hedge_confirmed": m["hedge_confirmed"],
        "recall": m["recall"],
        "person_acc": (m["person_ok"] / m["person_n"]) if m["person_n"] else None,
        "status_flip_rate": flip_rate,
        "lang_match_rate": (lang_ok / lang_n) if lang_n else None,
        "no_ko_leak_rate": (no_ko_leak / no_ko_n) if no_ko_n else None,
        "placeholder_bad": placeholder_bad,
        "currency_ok_rate": (cur_ok / cur_n) if cur_n else None,
        "no_past_flip_rate": (np_ok / np_n) if np_n else None,
        "schema_error": 0,
        "tr_failed": int(bool(tr_failed)),
        "rows": m["rows"],
    }


def _finish_for_lang(llm_items, conv, lang):
    """미답 질문 규칙 항목을 보는 사람 언어(lang)로 생성해 합친다(실제 live_card.make_card와 동일)."""
    msgs = RE.messages(conv)
    by_mid = {}
    for name in conv["participants"]:
        for r in L.unanswered_to(msgs, name, lang if lang in L.UNANSWERED else "en"):
            mid = r["evidence"][0]
            it = by_mid.get(mid)
            if it is None:
                by_mid[mid] = Item(type="question", status="미결", summary=r["text"], owner=None,
                                   target_users=[name], evidence_ids=[mid], confidence=1.0)
            elif name not in it.target_users:
                it.target_users.append(name)
    rules = [by_mid[k] for k in sorted(by_mid)]
    ruled = {e for r in rules for e in r.evidence_ids}
    rule_targets = {}
    for r in rules:
        for e in r.evidence_ids:
            rule_targets.setdefault(e, set()).update(t.lower() for t in r.target_users)
    spk = {m["id"]: m["user"] for m in msgs}
    kept = []
    for it in llm_items:
        ev = it.evidence_ids
        is_ruled_q = (it.type == "question" and ev and min(ev) in rule_targets
                      and (not it.target_users or any(t.lower() in rule_targets[min(ev)] for t in it.target_users)))
        if (ev and set(ev) <= ruled) or is_ruled_q:
            continue
        if len(ev) >= 4 and ruled & set(ev):
            rem = [e for e in ev if e == min(ev) or e not in ruled]
            if rem and not (it.status == "확정" and it.type in ("decision", "question") and len({spk[e] for e in rem if e in spk}) < 2):
                it = it.model_copy(update={"evidence_ids": rem})
        kept.append(it)
    return kept, rules


def _error_metrics(err_msg):
    return {"status_acc": None, "critical_mislabel": None, "hedge_confirmed": None, "recall": None,
            "person_acc": None, "status_flip_rate": None, "lang_match_rate": None, "no_ko_leak_rate": None,
            "placeholder_bad": None, "currency_ok_rate": None, "no_past_flip_rate": None,
            "schema_error": 1, "tr_failed": 0, "error": err_msg, "rows": []}


def run_comparison(convs, langs, seeds, temperature, out_dir, llm_call=None, chat_fn=None, tr_fn=None):
    os.makedirs(out_dir, exist_ok=True)
    records = []
    for conv in convs:
        sid = conv.get("scenario_id") or "conv"
        win = RE.messages(conv)
        parts = conv["participants"]
        for seed in seeds:
            # 1) B/B0용 공통 원문 한국어 추출 1회
            print(f"\n[{sid} seed {seed}] B 기준 추출(원문 -> ko) ...", end=" ", flush=True)
            base_llm, base_raw, t_base, base_err = _extract_with_system(win, parts, SYSTEM_V3, seed, temperature, llm_call)
            if base_llm is None:
                print(f"실패: {base_err}", flush=True)
                continue
            base_kept_ko, base_rules_ko = _finish_for_lang(copy.deepcopy(base_llm), conv, "ko")
            base_rows = evaluate(base_kept_ko + base_rules_ko, conv)["rows"]
            print(f"{t_base}s", flush=True)

            for lang in langs:
                # --- Mode B (CORE 현재 방식: 추출 1회 공유 -> LLM 요약만 상태 반영·이름 보호·용어집·문맥 번역) ---
                b_kept, b_rules = _finish_for_lang(copy.deepcopy(base_llm), conv, lang)
                t_b_tr, b_tr_failed = 0.0, False
                if lang != "ko" and b_kept:
                    ctx = [m["text"] for m in win if L.detect_lang(m["text"]) == lang]
                    texts = [it.summary for it in b_kept]
                    statuses = [it.status for it in b_kept]
                    if tr_fn is not None:
                        tr_out, t_tr = tr_fn(texts, lang, list(parts), ctx, statuses)
                    else:
                        tr_out, t_tr = L.translate(texts, lang, list(parts), ctx, statuses=statuses)
                    if isinstance(t_tr, str):
                        b_tr_failed = True
                    else:
                        t_b_tr = t_tr or 0.0
                    for it, txt in zip(b_kept, tr_out):
                        it.summary = txt
                b_items = b_kept + b_rules
                mb = quality_metrics(b_items, conv, lang, base_rows, tr_failed=b_tr_failed)
                records.append({"scenario": sid, "seed": seed, "mode": "B_ext_then_tr", "lang": lang,
                                "metrics": mb, "seconds_total": round(t_base + t_b_tr, 2), "seconds_incremental": round(t_b_tr, 2),
                                "items": [it.model_dump() for it in b_items]})
                print(f"  B_ext_then_tr  [{lang}] status={mb['status_acc']:.2f} crit={mb['critical_mislabel']} flip={mb['status_flip_rate']:.2f} lang={mb['lang_match_rate']} no_past={mb['no_past_flip_rate']} fail={b_tr_failed} (+{t_b_tr}s)", flush=True)

                # --- Mode B0 (단순 번역: 이름 보호·용어집·문맥·상태 없음) ---
                b0_kept, b0_rules = _finish_for_lang(copy.deepcopy(base_llm), conv, lang)
                t_b0_tr = 0.0
                if lang != "ko" and b0_kept:
                    tr0, t_b0_tr = translate_plain([it.summary for it in b0_kept], lang, chat_fn)
                    for it, txt in zip(b0_kept, tr0):
                        it.summary = txt
                b0_items = b0_kept + b0_rules
                mb0 = quality_metrics(b0_items, conv, lang, base_rows)
                records.append({"scenario": sid, "seed": seed, "mode": "B0_plain_tr", "lang": lang,
                                "metrics": mb0, "seconds_total": round(t_base + t_b0_tr, 2), "seconds_incremental": round(t_b0_tr, 2),
                                "items": [it.model_dump() for it in b0_items]})
                print(f"  B0_plain_tr    [{lang}] status={mb0['status_acc']:.2f} crit={mb0['critical_mislabel']} flip={mb0['status_flip_rate']:.2f} lang={mb0['lang_match_rate']} no_past={mb0['no_past_flip_rate']} (+{t_b0_tr}s)", flush=True)

                # --- Mode C (원문 -> 바로 목표 언어로 추출) ---
                if lang == "ko":
                    c_items, t_c, c_err = base_kept_ko + base_rules_ko, t_base, None
                else:
                    c_llm, _, t_c, c_err = _extract_with_system(win, parts, system_for_lang(lang), seed, temperature, llm_call)
                    if c_llm is not None:
                        ck, cr = _finish_for_lang(c_llm, conv, lang)
                        c_items = ck + cr
                    else:
                        c_items = []
                mc = _error_metrics(c_err) if c_err else quality_metrics(c_items, conv, lang, base_rows)
                records.append({"scenario": sid, "seed": seed, "mode": "C_direct_lang", "lang": lang,
                                "metrics": mc, "seconds_total": t_c, "seconds_incremental": t_c,
                                "items": [it.model_dump() for it in c_items]})
                if c_err:
                    print(f"  C_direct_lang  [{lang}] SCHEMA ERROR: {c_err[:80]} ({t_c}s)", flush=True)
                else:
                    print(f"  C_direct_lang  [{lang}] status={mc['status_acc']:.2f} crit={mc['critical_mislabel']} flip={mc['status_flip_rate']:.2f} lang={mc['lang_match_rate']} no_past={mc['no_past_flip_rate']} ({t_c}s)", flush=True)

                # --- Mode A (대화 전체를 목표 언어로 번역 -> 번역된 대화에서 추출) ---
                try:
                    tr_win, t_tr_msg = translate_messages(win, lang, chat_fn)
                    tr_conv = {**conv, "messages": tr_win}
                    a_llm, _, t_a_ext, a_err = _extract_with_system(tr_win, parts, system_for_lang(lang), seed, temperature, llm_call)
                    if a_llm is not None:
                        ak, ar = _finish_for_lang(a_llm, tr_conv, lang)
                        a_items = ak + ar
                    else:
                        a_items = []
                    t_a_tot = round(t_tr_msg + t_a_ext, 2)
                except Exception as e:  # noqa: BLE001
                    tr_win, a_items, a_err, t_a_tot = [], [], str(e)[:300], 0.0
                ma = _error_metrics(a_err) if a_err else quality_metrics(a_items, conv, lang, base_rows)
                records.append({"scenario": sid, "seed": seed, "mode": "A_tr_then_ext", "lang": lang,
                                "metrics": ma, "seconds_total": t_a_tot, "seconds_incremental": t_a_tot,
                                "items": [it.model_dump() for it in a_items], "translated_messages": tr_win})
                if a_err:
                    print(f"  A_tr_then_ext  [{lang}] ERROR: {a_err[:80]} ({t_a_tot}s)", flush=True)
                else:
                    print(f"  A_tr_then_ext  [{lang}] status={ma['status_acc']:.2f} crit={ma['critical_mislabel']} flip={ma['status_flip_rate']:.2f} lang={ma['lang_match_rate']} no_past={ma['no_past_flip_rate']} ({t_a_tot}s)", flush=True)

                save({"scenario": sid, "seed": seed, "lang": lang,
                      "A_tr_then_ext": {"metrics": ma, "items": [it.model_dump() for it in a_items], "translated_messages": tr_win},
                      "B_ext_then_tr": {"metrics": mb, "items": [it.model_dump() for it in b_items]},
                      "B0_plain_tr": {"metrics": mb0, "items": [it.model_dump() for it in b0_items]},
                      "C_direct_lang": {"metrics": mc, "items": [it.model_dump() for it in c_items]}},
                     os.path.join(out_dir, f"{sid}_s{seed}_{lang}.json"))

    summary = summarize_translate(records, langs)
    meta = {"started": os.path.basename(out_dir), "n_convs": len(convs), "langs": langs,
            "seeds": seeds, "temperature": temperature, "model": L.MODEL}
    save({"meta": meta, "summary": summary}, os.path.join(out_dir, "summary.json"))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_md(summary, meta))
    return summary, meta


def _avg(vals):
    vs = [v for v in vals if v is not None]
    return round(statistics.mean(vs), 3) if vs else None


def summarize_translate(records, langs):
    keys = ("status_acc", "critical_mislabel", "hedge_confirmed", "recall", "person_acc",
            "status_flip_rate", "lang_match_rate", "no_ko_leak_rate", "currency_ok_rate", "no_past_flip_rate", "placeholder_bad")

    def agg(rs, mode):
        out = {k: _avg([r["metrics"][k] for r in rs]) for k in keys}
        out["schema_errors"] = sum(r["metrics"].get("schema_error", 0) for r in rs)
        out["tr_failures"] = sum(r["metrics"].get("tr_failed", 0) for r in rs)
        out["mean_sec_per_lang"] = _avg([r["seconds_total"] for r in rs])
        by_run = {}
        for r in rs:
            by_run.setdefault((r["scenario"], r["seed"]), []).append(r)
        totals = []
        for run_rs in by_run.values():
            if mode in ("B_ext_then_tr", "B0_plain_tr"):
                base_s = run_rs[0]["seconds_total"] - run_rs[0]["seconds_incremental"]
                totals.append(base_s + sum(r["seconds_incremental"] for r in run_rs))
            else:
                totals.append(sum(r["seconds_total"] for r in run_rs))
        out["mean_sec_all_langs"] = _avg(totals)
        return out

    overall = {m: agg([r for r in records if r["mode"] == m], m) for m in MODES}
    by_lang = {
        m: {l: agg([r for r in records if r["mode"] == m and r["lang"] == l], m) for l in langs}
        for m in MODES
    }
    return {"overall": overall, "by_lang": by_lang}


def to_md(summary, meta):
    def fmt(v):
        return "-" if v is None else f"{v:.2f}" if isinstance(v, float) else str(v)

    lines = [
        f"# 번역 방식 비교 실험 결과 {meta['started']}",
        "",
        f"- 대화 {meta['n_convs']}개 · 언어 {','.join(meta['langs'])} · 모델 {meta['model']} · temperature {meta['temperature']} · seed {meta['seeds']}",
        "- 방식: **A** 번역→추출 / **B** 추출→번역(CORE, 보호+용어집+문맥+상태) / **B0** 추출→단순번역 / **C** 바로 내 언어로 추출",
        "- `4언어 총초`: 같은 그룹방에서 4언어 카드를 모두 만들 때 걸리는 시간(B·B0는 추출 1회 공유).",
        "",
        "## 전체 평균 (4개 언어)",
        "",
        "| 방식 | status_acc | 치명 오표시 | 흐리는→확정 | recall | 상태 뒤집힘 | 언어 일치 | 한글 누출 없음 | 통화 보존 | 비확정 완료형 없음 | 스키마 오류 | 4언어 총초 |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in MODES:
        o = summary["overall"][m]
        lines.append(
            f"| {m} | {fmt(o['status_acc'])} | {fmt(o['critical_mislabel'])} | {fmt(o['hedge_confirmed'])} | "
            f"{fmt(o['recall'])} | {fmt(o['status_flip_rate'])} | {fmt(o['lang_match_rate'])} | "
            f"{fmt(o['no_ko_leak_rate'])} | {fmt(o['currency_ok_rate'])} | {fmt(o['no_past_flip_rate'])} | "
            f"{o['schema_errors']} | {fmt(o['mean_sec_all_langs'])} |"
        )

    lines += [
        "",
        "## 언어별 상세",
        "",
        "| 언어 | 방식 | status_acc | 치명 오표시 | 흐리는→확정 | 상태 뒤집힘 | 언어 일치 | 통화 보존 | 비확정 완료형 없음 | 스키마 오류 | 초 |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for l in meta["langs"]:
        for m in MODES:
            o = summary["by_lang"][m][l]
            lines.append(
                f"| {l} | {m} | {fmt(o['status_acc'])} | {fmt(o['critical_mislabel'])} | {fmt(o['hedge_confirmed'])} | "
                f"{fmt(o['status_flip_rate'])} | {fmt(o['lang_match_rate'])} | {fmt(o['currency_ok_rate'])} | "
                f"{fmt(o['no_past_flip_rate'])} | {o['schema_errors']} | {fmt(o['mean_sec_per_lang'])} |"
            )

    lines += ["", "## 남은 일", "", "- 팀이 교차 라벨링한 `eval_data/gold/` 개발 세트(84개)가 확정되면 언어별 번역 방식 비교를 다시 잰다."]
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="번역 방식 비교 실험 (A 번역->추출 / B 추출->번역 / C 직접 추출)")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--final", action="store_true", help="봉인된 평가 세트(최종 평가 1회)")
    ap.add_argument("--langs", default="ko,ja,en,zh", help="비교할 목표 언어 목록")
    ap.add_argument("--seeds", default="1", help="쉼표로 구분")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--model", default=None, help="Ollama 모델 이름 (기본 live_card.MODEL)")
    ap.add_argument("--stratified", type=int, default=0, help="개발 세트에서 주제 대역별 균등 표집 개수 (0=전체)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    if a.model:
        L.MODEL = a.model
    files, _ = RE.select_files(a.files, a.final, a.root)
    if not files:
        raise SystemExit("평가할 gold 파일이 없습니다. --files 로 지정하세요.")
    if a.stratified:
        from eval_tools import run_model_eval as RME
        files = RME.stratified_dev_files(files, a.stratified)
    convs = [load(f) for f in files]
    langs = [x.strip() for x in a.langs.split(",") if x.strip()]
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", "translate_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_comparison(convs, langs, seeds, a.temperature, out)
    print(open(os.path.join(out, "summary.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
