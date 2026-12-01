"""PoC 2 v2 - 프롬프트 개선 + 후처리 규칙 + 평가 확장. 프롬프트와 모델 원문 응답을 전부 저장한다.

실행(이 폴더에서):  python poc2_v2.py --matrix --log poc2_runs/matrix.log
조건:  A = 기존 프롬프트(poc2_extract.SYSTEM)       B = 개선 프롬프트(SYSTEM_V2)
       C = B + 후처리 규칙                           D = A + 후처리 규칙
데이터: dev = sample_conversation.json (튜닝에 사용),  held = heldout_conversation.json (개선 전에 작성, 튜닝에 사용 안 함)
저장:   poc2_runs/<조건>_<데이터>_r<회차>.json  (system/user 프롬프트, 원문 응답, 파싱 결과, 규칙 적용 로그, 지표)
"""
import argparse, json, os, re, sys, time

import requests
from pydantic import ValidationError

from typing import List, Literal, Optional
from pydantic import BaseModel, Field
from poc2_extract import SYSTEM as SYSTEM_V1, Result, Item, build_prompt

SYSTEM_V2 = """너는 다국어(한국어·일본어·영어) 그룹 채팅에서 '질문 / 할 일 / 결정' 항목을 뽑는 추출기다.
요약문을 쓰지 말고, 반드시 주어진 JSON 스키마만 채워라. summary는 한국어 한 문장.

[항목 종류]
- question: 특정 사람에게 한 질문이나 요청. 답이 달리지 않았으면 status는 '미결'.
- task: 누군가 하기로 했거나 해 달라고 요청받은 일.
- decision: 여럿이 함께 정해야 하는 사안(날짜, 방법, 선택 등).
결정 사항을 '~했는가?' 같은 질문 형태로 바꿔 쓰지 마라. 결정은 decision으로 쓴다.

[사람 필드]
- question 항목: target_users에 질문·요청을 받은 사람 이름을 넣는다.
- task 항목: owner에 담당자 이름을 넣는다.
- 이름은 참여자 목록의 표기 그대로 쓴다. 'さん', '님' 같은 호칭은 붙이지 않는다. 대상이 불분명하면 비워 둔다.

[상태 판정] - 반드시 지켜라
- 확정: 2명 이상의 명시적 동의, 투표 종료, 담당자의 명시적 수락이 있을 때만. 근거 메시지 ID를 evidence_ids에 모두 넣는다. 한 사람의 의견이나 사실 보고만으로는 확정이 아니다.
- 보류: '나중에', '다음에', '월요일에 다시' 같은 명시적 연기 표현이 있을 때.
- 미결: 제안·질문 후 합의 신호가 없거나, 투표가 동률·진행 중일 때. 한 명만 호응했거나 '아마', 'probably', 'sounds good' 같은 불확실하거나 가벼운 반응만 있으면 확정이 아니라 미결. 답이 없는 질문도 미결.
- 확인 필요: 요청이나 제안에 완곡·간접 표현(検討します, 善処します, 'we'll see', '다음에 밥 한번')으로만 답했고 후속 확인이 없을 때. 이런 표현은 거절일 수도 있으니 뜻을 추측해서 확정하지 마라.
애매하면 더 보수적인 라벨(확정 -> 미결/확인 필요)을 고른다.

[빠뜨리지 않기]
- 대화에 서로 다른 주제가 여러 개면 주제마다 항목을 따로 만든다. 한 항목에 여러 주제를 섞지 마라.
- 답이 없는 질문·요청도 반드시 항목으로 넣는다.
- 인사·잡담(밥 한번 먹자 같은 인사치레 포함)은 항목으로 만들지 않는다."""

SYSTEM_V3 = SYSTEM_V2 + """

[필수 필드] - 스키마가 강제한다
- 모든 항목의 evidence_ids에는 그 항목의 근거가 된 메시지 ID를 1개 이상 반드시 넣는다.
- task 항목은 owner를, question 항목은 target_users를 대화에서 알 수 있으면 반드시 채운다."""


class Item3(BaseModel):
    type: Literal["question", "task", "decision"]
    summary: str
    status: Literal["확정", "보류", "미결", "확인 필요"]
    owner: Optional[str]  # 필수 키(null 허용)
    target_users: List[str]  # 필수 키
    evidence_ids: List[int] = Field(min_length=1, max_length=8)  # 근거 ID 1~8개 (상한은 폭주 방지용)
    confidence: float


class Result3(BaseModel):
    items: List[Item3]


HONORIFICS = re.compile(r"(さん|くん|ちゃん|님|씨|-san)$")
_KO_CHO = ("g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h")
_KO_JUNG = ("a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i")
_KO_JONG = ("", "k", "k", "k", "n", "n", "n", "t", "l", "k", "m", "p", "s", "t", "p", "t", "m", "p", "p", "s", "ss", "ng", "t", "t", "k", "t", "p", "t")


def _ko_to_latin(text):
    out = []
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            idx = code - 0xAC00
            out.append(_KO_CHO[idx // 588] + _KO_JUNG[(idx % 588) // 28] + _KO_JONG[idx % 28])
        else:
            out.append(ch)
    return "".join(out)


def _phonetic(text):
    s = re.sub(r"[^a-z]", "", text.lower())
    s = s.replace("eu", "").replace("ks", "x").replace("ph", "p").replace("ck", "k").replace("ch", "k")
    s = s.replace("c", "k").replace("r", "l").replace("v", "b").replace("f", "p").replace("z", "j")
    return re.sub(r"(.)\1+", r"\1", s)


def norm_name(n, participants):
    if not n:
        return n
    n = HONORIFICS.sub("", n.strip())
    for p in participants:
        if p.lower() == n.lower():
            return p
    # 한글 음차(예: '에마' -> 'Emma', '하루토' -> 'Haruto')를 라틴 표기 참여자 이름에 안전하게 매핑
    if any(0xAC00 <= ord(ch) <= 0xD7A3 for ch in n):
        from difflib import SequenceMatcher
        key = _phonetic(_ko_to_latin(n))
        if len(key) >= 2:
            scored = []
            for p in participants:
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9 _.-]*", p):
                    pk = _phonetic(p)
                    if pk:
                        scored.append((SequenceMatcher(None, key, pk).ratio(), p))
            scored.sort(reverse=True)
            if scored and scored[0][0] >= 0.80 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.15):
                return scored[0][1]
    return n


def apply_rules(items, conv):
    """R1 근거 없는 확정 강등 / R2 결정·질문의 확정은 서로 다른 발화자 2명 미만이면 미결 / R3 호칭 제거"""
    log, spk, parts = [], {m["id"]: m["user"] for m in conv["messages"]}, list(conv["participants"])
    for i, it in enumerate(items):
        o = norm_name(it.owner, parts)
        if o != it.owner:
            log.append(f"R3 item{i} owner {it.owner!r} -> {o!r}"); it.owner = o
        t = [norm_name(x, parts) for x in it.target_users]
        if t != it.target_users:
            log.append(f"R3 item{i} target_users {it.target_users!r} -> {t!r}"); it.target_users = t
        if it.status == "확정" and not it.evidence_ids:
            it.status = "확인 필요"; log.append(f"R1 item{i}: 근거 없는 확정 -> 확인 필요")
        if it.status == "확정" and it.type in ("decision", "question"):
            who = {spk[e] for e in it.evidence_ids if e in spk}
            if len(who) < 2:
                it.status = "미결"; log.append(f"R2 item{i}: 발화자 {len(who)}명뿐인 {it.type} 확정 -> 미결")
    return log


def evaluate(items, conv):
    gold = conv["gold_items"]
    pairs = []
    for gi, g in enumerate(gold):
        for ii, it in enumerate(items):
            ov = len(set(it.evidence_ids) & set(g["anchor_ids"]))
            if ov:
                pairs.append((ov, gi, ii))
    pairs.sort(key=lambda x: (-x[0], x[1], x[2]))
    gmap, used = {}, set()
    for ov, gi, ii in pairs:
        if gi in gmap or ii in used:
            continue
        gmap[gi] = ii; used.add(ii)
    rows, rec, st, ty, pe, pe_n, crit = [], 0, 0, 0, 0, 0, 0
    for gi, g in enumerate(gold):
        it = items[gmap[gi]] if gi in gmap else None
        rec += bool(it)
        st += bool(it and it.status == g["status"])
        ty += bool(it and it.type == g["type"])
        p_ok = None
        if "target" in g:
            pe_n += 1
            names = [x.lower() for x in ([it.owner] if it and it.owner else []) + (it.target_users if it else [])]
            p_ok = g["target"].lower() in names
            pe += p_ok
        if it and it.status == "확정" and g["status"] != "확정":
            crit += 1
        rows.append({"gid": g["gid"], "gold_type": g["type"], "gold_status": g["status"], "gold_target": g.get("target"),
                     "pred_type": it.type if it else None, "pred_status": it.status if it else "(놓침)",
                     "pred_owner": it.owner if it else None, "pred_targets": it.target_users if it else None,
                     "pred_evidence": it.evidence_ids if it else None, "status_ok": bool(it and it.status == g["status"]),
                     "person_ok": p_ok, "note": g["note"]})
    bad = set(conv.get("must_not_be_confirmed_ids", []))
    hedge = sum(1 for it in items if it.status == "확정" and set(it.evidence_ids) & bad)
    n = len(gold)
    tq = [it for it in items if it.type in ("task", "question")]
    filled = sum(1 for it in tq if (it.owner if it.type == "task" else it.target_users))
    return {"gold_n": n, "recall": rec / n, "status_acc": st / n, "type_acc": ty / n,
            "no_evidence_items": sum(1 for it in items if not it.evidence_ids),
            "person_filled": f"{filled}/{len(tq)}",
            "person_ok": pe, "person_n": pe_n, "critical_mislabel": crit, "hedge_confirmed": hedge,
            "items": len(items), "spurious_items": len(items) - len(used), "rows": rows}


_NO_THINK_MODELS = set()
THINK = False
KEEP_ALIVE = os.environ.get("OLLAMA_KEEP_ALIVE", "2h")
TIMEOUT = int(os.environ.get("OLLAMA_TIMEOUT", "180"))


def unload_model(model, host):
    """모델 전환 시 이전 모델을 VRAM에서 내려 메모리 경합을 막는다(실패해도 무시)."""
    try:
        requests.post(f"{host}/api/generate", json={"model": model, "keep_alive": 0}, timeout=15)
    except requests.exceptions.RequestException:
        pass


THINK_BRIEF = "\n사고(thinking)는 핵심 판단만 간결하게(영어로 5~8줄 이내) 정리하고 바로 JSON을 출력하라."


def call_ollama(model, system, user, host, seed, schema=None, temperature=0):
    num_predict = 4096 if THINK else 2048
    sys_msg = (system + THINK_BRIEF) if (THINK and model not in _NO_THINK_MODELS) else system
    body = {"model": model,
            "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": user}],
            "format": (schema or Result).model_json_schema(), "stream": False,
            "keep_alive": KEEP_ALIVE,  # 기본 5분이면 쉬는 동안 모델이 내려가 다음 호출이 느리다
            "options": {"temperature": temperature, "seed": seed, "num_ctx": 8192, "num_predict": num_predict}}
    if model not in _NO_THINK_MODELS:
        body["think"] = THINK
    t = time.time()
    for attempt in (1, 2, 3):
        try:
            r = requests.post(f"{host}/api/chat", json=body, timeout=TIMEOUT)
            if r.status_code == 400 and "think" in body and "think" in (getattr(r, "text", "") or "").lower():
                _NO_THINK_MODELS.add(model)
                body.pop("think", None)
                r = requests.post(f"{host}/api/chat", json=body, timeout=TIMEOUT)
            r.raise_for_status()
            break
        except requests.exceptions.RequestException as e:  # 시간 초과, 연결 끊김, Ollama 실행기 오류(500)는 다시 시도
            print(f"ollama error (attempt {attempt}): {e}", flush=True)
            if attempt == 3:
                raise
            time.sleep(3)
    j = r.json()
    return j["message"]["content"], time.time() - t, {k: j.get(k) for k in ("eval_count", "prompt_eval_count")}


def run_one(cond, system, rules, ds, path, a, rep, schema=None):
    conv = json.load(open(path, encoding="utf-8"))
    user = build_prompt(conv)
    raw, sec, meta = call_ollama(a.model, system, user, a.host, a.seed, schema)
    rec = {"condition": cond, "dataset": ds, "repeat": rep, "model": a.model,
           "options": {"temperature": 0, "seed": a.seed, "num_ctx": 8192, "num_predict": 2048, "think": False, "format": ("Result3 JSON schema (evidence_ids 1~8개, owner/target_users 필수)" if schema else "Result JSON schema")},
           "rules_enabled": rules, "system_prompt": system, "user_prompt": user, "raw_response": raw,
           "seconds": round(sec, 1), "ollama_meta": meta}
    try:
        res = (schema or Result).model_validate_json(raw)
    except ValidationError as e:
        rec.update({"schema_error": str(e)[:500], "metrics": None})
        return rec
    rec["parsed_items_before_rules"] = [it.model_dump() for it in res.items]
    rec["rules_log"] = apply_rules(res.items, conv) if rules else []
    rec["parsed_items_final"] = [it.model_dump() for it in res.items]
    rec["metrics"] = evaluate(res.items, conv)
    return rec


DATA = {"dev": "sample_conversation.json", "held": "heldout_conversation.json"}


def sig(rec):
    return json.dumps([(i["type"], i["status"], sorted(i["evidence_ids"])) for i in rec.get("parsed_items_final", [])], ensure_ascii=False)


def summarize():
    recs = {}
    for f in sorted(os.listdir("poc2_runs")):
        if re.match(r"[A-F]_(dev|held)_r\d\.json$", f):
            r = json.load(open(os.path.join("poc2_runs", f), encoding="utf-8"))
            recs.setdefault((r["condition"], r["dataset"]), []).append(r)
    summary = []
    for (cond, ds), rs in sorted(recs.items()):
        m = rs[0].get("metrics") or {}
        summary.append({"condition": cond, "dataset": ds, "stable_between_repeats": len({sig(x) for x in rs}) == 1,
                        **{k: v for k, v in m.items() if k != "rows"}, "seconds": rs[0]["seconds"]})
    json.dump(summary, open("poc2_runs/summary.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("cond data  recall status type  person(ok) person_filled no_evid critical hedge_conf items spurious stable")
    for s in summary:
        print(f"{s['condition']:4} {s['dataset']:5} {s['recall']:.2f}   {s['status_acc']:.2f}   {s['type_acc']:.2f}  {s['person_ok']}/{s['person_n']}        {s['person_filled']:6}        {s['no_evidence_items']}       {s['critical_mislabel']}        {s['hedge_confirmed']}          {s['items']}     {s['spurious_items']}       {s['stable_between_repeats']}")


def rescore():
    for f in sorted(os.listdir("poc2_runs")):
        if re.match(r"[A-F]_(dev|held)_r\d\.json$", f):
            path = os.path.join("poc2_runs", f)
            r = json.load(open(path, encoding="utf-8"))
            if "parsed_items_final" not in r:
                continue
            conv = json.load(open(DATA[r["dataset"]], encoding="utf-8"))
            r["metrics"] = evaluate([Item(**d) for d in r["parsed_items_final"]], conv)
            json.dump(r, open(path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)


def matrix(a):
    os.makedirs("poc2_runs", exist_ok=True)
    call_ollama(a.model, "ok", "ok", a.host, a.seed)  # 모델 로딩(워밍업)
    conds = [("A", SYSTEM_V1, False, None), ("B", SYSTEM_V2, False, None), ("C", SYSTEM_V2, True, None),
             ("D", SYSTEM_V1, True, None), ("E", SYSTEM_V3, False, Result3), ("F", SYSTEM_V3, True, Result3)]
    if a.only:
        conds = [c for c in conds if c[0] in a.only.split(",")]
    for cond, system, rules, schema in conds:
        for ds, path in DATA.items():
            for rep in (1, 2):
                rec = run_one(cond, system, rules, ds, path, a, rep, schema)
                json.dump(rec, open(f"poc2_runs/{cond}_{ds}_r{rep}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                print(f"done {cond} {ds} r{rep} {rec['seconds']}s", flush=True)
    summarize()
    print("ALL DONE")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--matrix", action="store_true")
    ap.add_argument("--rescore", action="store_true")
    ap.add_argument("--only", default=None, help="예: E,F")
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--host", default="http://localhost:11434")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--log", default=None)
    a = ap.parse_args()
    if a.log:
        os.makedirs(os.path.dirname(a.log) or ".", exist_ok=True)
        sys.stdout = open(a.log, "w", encoding="utf-8", buffering=1)
    if a.rescore:
        rescore(); summarize()
    if a.matrix:
        matrix(a)
