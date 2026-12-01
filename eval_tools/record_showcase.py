"""실제 Ollama qwen3:8b (think=True) 스트림을 녹화해 demo/showcase_bundle.json 에 기록한다.

Claude의 Bridge.md 요청 #1:
  bundle.llm_trace.recorded_stream = [{"t": ms, "type": "think|token|rule|llm_done|done", ...}]
  + 실제 raw_items / rule_events / final_items_ko / cards_by_viewer(4언어 실제 번역) 저장.

실행: python -X utf8 eval_tools/record_showcase.py [--model qwen3:8b] [--bundle demo/showcase_bundle.json]
"""
import argparse
import copy
import json
import os
import re
import sys
import time

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402


def parse_rule_events(rules_log):
    """실제 rules_log 문자열 목록을 구조화된 rule_events 배열로 변환한다."""
    out = []
    for line in rules_log:
        m = re.match(r"^([A-Za-z0-9_]+)\s+(.*)$", line.strip())
        rule = m.group(1) if m else "RULE"
        rest = m.group(2) if m else line.strip()
        sev = "block" if ("-> 확인 필요" in line or "-> 미결" in line) else ("warn" if "-> 보류" in line else "info")
        out.append({"rule": rule, "severity": sev, "line": line.strip(), "reason": rest})
    return out


def record_bundle(bundle_path, model="qwen3:8b"):
    with open(bundle_path, encoding="utf-8") as fh:
        bundle = json.load(fh)
    scen = bundle["scenario"]
    parts = scen["participants"]
    win = scen["messages"]
    conv = {"participants": parts,
            "messages": [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in win]}

    L.MODEL = model
    prompt = L.build_prompt(conv)
    body = {
        "model": model,
        "messages": [{"role": "system", "content": L.SYSTEM_V3 + E.THINK_BRIEF}, {"role": "user", "content": prompt}],
        "format": L.Result3.model_json_schema(),
        "stream": True,
        "keep_alive": E.KEEP_ALIVE,
        "options": {"temperature": 0, "seed": 1, "num_ctx": 8192, "num_predict": 4096},
    }
    if model not in E._NO_THINK_MODELS:
        body["think"] = True

    print(f"[record_showcase] Calling {model} (think=True, stream=True) on {len(win)} msgs ...", flush=True)
    t0 = time.time()
    recorded = [{"t": 0, "type": "start", "model": model, "think": True, "messages": len(win)}]
    think_parts, raw_parts = [], []

    r = requests.post(f"{L.HOST}/api/chat", json=body, stream=True, timeout=240)
    if r.status_code == 400 and "think" in body:
        E._NO_THINK_MODELS.add(model)
        body.pop("think", None)
        r = requests.post(f"{L.HOST}/api/chat", json=body, stream=True, timeout=240)
    r.raise_for_status()
    for line in r.iter_lines(decode_unicode=True):
        if not line:
            continue
        chunk = json.loads(line)
        ms = int((time.time() - t0) * 1000)
        msg = chunk.get("message") or {}
        if msg.get("thinking"):
            think_parts.append(msg["thinking"])
            recorded.append({"t": ms, "type": "think", "text": msg["thinking"]})
        if msg.get("content"):
            raw_parts.append(msg["content"])
            recorded.append({"t": ms, "type": "token", "text": msg["content"]})
        if chunk.get("done"):
            recorded.append({"t": ms, "type": "llm_done", "seconds": round(time.time() - t0, 2),
                             "eval_count": chunk.get("eval_count"), "prompt_eval_count": chunk.get("prompt_eval_count")})

    raw = "".join(raw_parts)
    parsed = L.Result3.model_validate_json(raw)
    raw_items = [it.model_dump() for it in parsed.items]
    items = [L.Item(**it) for it in raw_items]
    ids = {m["id"] for m in win}
    for it in items:
        it.evidence_ids = [e for e in it.evidence_ids if e in ids]
    rules_log = L.apply_rules(items, conv)
    rules_log += L.card_rules(items, win)
    items = L.dedup_and_align(items, win)

    for name, lang in parts.items():
        for uq in L.unanswered_to(win, name, lang if lang in L.UNANSWERED else "en"):
            rules_log.append(f"UNANSWERED #{uq['evidence'][0]}: {name} 미답 질문 복구")

    ms_rules = int((time.time() - t0) * 1000)
    for rl in rules_log:
        recorded.append({"t": ms_rules, "type": "rule", "line": rl})
    total_sec = round(time.time() - t0, 2)
    recorded.append({"t": int((time.time() - t0) * 1000), "type": "done",
                     "items": [it.model_dump() for it in items], "rules_log": rules_log, "seconds": total_sec})
    print(f"[record_showcase] LLM+rules done in {total_sec}s: {len(recorded)} events, {len(items)} items, {len(rules_log)} rule logs", flush=True)

    # 실제 4인 4언어 카드 생성 (personalize + cached_translate)
    L._TRANSLATE_CACHE.clear()
    authors = {m["id"]: (m["user"], m["text"]) for m in win}
    cards = {}
    for viewer, lang in parts.items():
        rule_its = L.unanswered_to(win, viewer, lang if lang in L.UNANSWERED else "en")
        secs = L.personalize(copy.deepcopy(items), viewer, rule_its, authors)
        flat = [it for s in secs for it in s["items"] if it.get("source") == "llm"]
        ctx = [m["text"] for m in win if L.detect_lang(m["text"]) == lang]
        tr, t_tr = L.cached_translate([it["text"] for it in flat], lang, list(parts), ctx,
                                      statuses=[it["status"] for it in flat])
        for it, txt in zip(flat, tr):
            it["text"] = txt
        cards[viewer] = {
            "viewer": viewer,
            "lang": lang,
            "cache": "NATIVE (0.0s)" if lang == "ko" else (f"TRANSLATED ({t_tr}s)" if isinstance(t_tr, (int, float)) else str(t_tr)),
            "sections": secs,
        }
        print(f"  card[{viewer}/{lang}]: {sum(len(s['items']) for s in secs)} items ({cards[viewer]['cache']})", flush=True)

    # thinking_chunks: 실제 thinking 원문을 줄/문단 단위로 분할(호환용)
    full_think = "".join(think_parts).strip()
    think_chunks = [ln.strip() for ln in full_think.splitlines() if ln.strip()][:24] if full_think else []

    bundle["meta"]["model"] = model
    bundle["meta"]["recorded_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    bundle["meta"]["recorded_seconds"] = total_sec
    bundle["meta"]["is_real_recording"] = True
    bundle["llm_trace"] = {
        "is_real_recording": True,
        "recorded_stream": recorded,
        "thinking_chunks": think_chunks,
        "raw_items": raw_items,
        "rules_log": rules_log,
        "rule_events": parse_rule_events(rules_log),
        "final_items_ko": [it.model_dump() for it in items],
    }
    bundle["cards_by_viewer"] = cards

    with open(bundle_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(bundle, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"[record_showcase] Saved genuine recording -> {bundle_path}", flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--bundle", default=os.path.join(REPO, "demo", "showcase_bundle.json"))
    a = ap.parse_args()
    record_bundle(a.bundle, a.model)


if __name__ == "__main__":
    main()
