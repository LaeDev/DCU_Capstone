"""PoC 2 v3 실험 - 주제별 분할 호출(T)과 다수결(V)

비교 방법 (모두 v3 프롬프트 + Result3 스키마, temperature 0):
  E  = 대화 전체를 한 번에 넣어 추출 (지난 실험의 최선 조건)
  T  = 1차 호출로 메시지를 주제별로 나누고, 주제마다 따로 추출해 합침
  +V = 같은 방법을 seed 3개로 돌려 항목을 근거 ID로 묶고 2표 이상인 것만 다수결로 남김

seed 6개(1~6)를 돌려서
  - 단일 실행 지표는 6개 평균
  - 다수결은 seed 1~3 묶음과 4~6 묶음을 각각 만들어 평균, 두 묶음의 결과가 얼마나 같은지(안정성)도 잼

실행: python poc2_v3.py --log poc3_runs/run.log
저장: poc3_runs/<E|T>_<dev|held>_s<seed>.json (프롬프트, 원문 응답, 주제 분할 결과, 항목), poc3_runs/summary.json
"""
import argparse, json, os, sys, time
from collections import Counter
from typing import List

from pydantic import BaseModel, Field, ValidationError

import requests

from poc2_extract import Item, build_prompt
from poc2_v2 import SYSTEM_V3, Result3, evaluate, DATA
from poc2_v2 import call_ollama as _call_ollama


def call_ollama(*args, **kw):
    """Ollama 실행기가 중간에 죽으면(연결 끊김·500) 잠시 기다렸다 3번까지 다시 시도한다."""
    for attempt in range(1, 4):
        try:
            return _call_ollama(*args, **kw)
        except (requests.exceptions.ConnectionError, requests.exceptions.HTTPError) as e:
            print(f"ollama error (attempt {attempt}): {e}", flush=True)
            if attempt == 3:
                raise
            time.sleep(10)

SEG_SYSTEM = """너는 다국어(한국어·일본어·영어) 그룹 채팅을 주제별로 나누는 도구다. 반드시 주어진 JSON 스키마만 채워라.
- 모든 메시지 ID를 정확히 한 주제에 넣는다. 빠뜨리거나 두 주제에 중복해 넣지 마라.
- 같은 사안(같은 일정, 같은 결정, 같은 질문과 그 답)에 관한 메시지는 떨어져 있어도 한 주제로 묶는다.
- 서로 다른 사안은 다른 주제로 나눈다.
- 인사·잡담은 label을 '잡담'으로 한 주제에 모은다.
- label은 한국어 짧은 명사구."""


class Topic(BaseModel):
    label: str
    message_ids: List[int] = Field(min_length=1, max_length=40)


class Segmentation(BaseModel):
    topics: List[Topic] = Field(min_length=1, max_length=15)


def extract(conv, a, seed):
    user = build_prompt(conv)
    raw, sec, meta = call_ollama(a.model, SYSTEM_V3, user, a.host, seed, Result3, a.temperature)
    try:
        items = [Item(**it.model_dump()) for it in Result3.model_validate_json(raw).items]
        err = None
    except ValidationError as e:
        items, err = [], str(e)[:300]
    return items, {"user_prompt": user, "raw_response": raw, "seconds": round(sec, 1), "schema_error": err}


def segment(conv, a, seed):
    user = build_prompt(conv)
    raw, sec, meta = call_ollama(a.model, SEG_SYSTEM, user, a.host, seed, Segmentation, a.temperature)
    ids = [m["id"] for m in conv["messages"]]
    topics, seen, err = [], set(), None
    try:
        seg = Segmentation.model_validate_json(raw)
        for t in seg.topics:
            mids = [i for i in t.message_ids if i in ids and i not in seen]
            seen.update(mids)
            if mids:
                topics.append({"label": t.label, "message_ids": sorted(mids)})
    except ValidationError as e:
        err = str(e)[:300]
    missing = [i for i in ids if i not in seen]
    if missing:
        topics.append({"label": "(미배정)", "message_ids": missing})
    return topics, {"user_prompt": user, "raw_response": raw, "seconds": round(sec, 1),
                    "schema_error": err, "unassigned_ids": missing}


def run_E(conv, a, seed):
    items, rec = extract(conv, a, seed)
    return items, {"method": "E", "seed": seed, "calls": [rec], "seconds": rec["seconds"]}


def run_T(conv, a, seed):
    topics, seg_rec = segment(conv, a, seed)
    calls, items, total = [seg_rec], [], seg_rec["seconds"]
    for t in topics:
        keep = set(t["message_ids"])
        sub = {**conv, "messages": [m for m in conv["messages"] if m["id"] in keep]}
        its, rec = extract(sub, a, seed)
        rec["topic"] = t
        calls.append(rec)
        total += rec["seconds"]
        items.extend(its)
    return items, {"method": "T", "seed": seed, "topics": topics, "calls": calls, "seconds": round(total, 1)}


CONSERVATIVE = ["확인 필요", "미결", "보류", "확정"]  # 동률이면 앞쪽(보수적)을 고름


def majority(values, tie_order=None):
    c = Counter(values)
    top = max(c.values())
    tied = [v for v in c if c[v] == top]
    if len(tied) == 1 or not tie_order:
        return tied[0]
    return min(tied, key=lambda v: tie_order.index(v) if v in tie_order else 99)


def vote(runs, min_votes):
    """runs: seed별 항목 목록. 근거 ID 자카드 0.3 이상이면 같은 항목으로 묶고, min_votes 이상 나온 묶음만 남긴다."""
    clusters = []
    for ri, items in enumerate(runs):
        for it in items:
            best, bj = None, 0.0
            for c in clusters:
                if any(r == ri for r, _ in c):
                    continue
                ev = set().union(*[set(x.evidence_ids) for _, x in c])
                s = set(it.evidence_ids)
                j = len(ev & s) / max(1, len(ev | s))
                if j > bj:
                    best, bj = c, j
            if best is not None and bj >= 0.3:
                best.append((ri, it))
            else:
                clusters.append([(ri, it)])
    out = []
    for c in clusters:
        if len(c) < min_votes:
            continue
        its = [x for _, x in c]
        need = (len(its) + 1) // 2
        cnt = Counter(e for x in its for e in set(x.evidence_ids))
        ev = sorted(e for e, k in cnt.items() if k >= need) or sorted(its[0].evidence_ids)
        owners = [x.owner for x in its if x.owner]
        targets = [tuple(sorted(x.target_users)) for x in its if x.target_users]
        out.append(Item(type=majority([x.type for x in its]), summary=its[0].summary,
                        status=majority([x.status for x in its], CONSERVATIVE),
                        owner=majority(owners) if owners else None,
                        target_users=list(majority(targets)) if targets else [],
                        evidence_ids=ev, confidence=len(c) / len(runs)))
    return out


KEYS = ["recall", "status_acc", "type_acc", "person_ok", "critical_mislabel", "hedge_confirmed",
        "no_evidence_items", "items", "spurious_items"]


def mean_metrics(ms):
    return {k: round(sum(m[k] for m in ms) / len(ms), 3) for k in KEYS}


def agreement(m1, m2):
    """두 결과에서 정답 항목별 예측 상태(놓침 포함)가 같은 비율"""
    a = [r["pred_status"] for r in m1["rows"]]
    b = [r["pred_status"] for r in m2["rows"]]
    return sum(x == y for x, y in zip(a, b)) / len(a)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--host", default="http://localhost:11434")
    ap.add_argument("--seeds", default="1,2,3,4,5,6")
    ap.add_argument("--log", default=None)
    ap.add_argument("--temperature", type=float, default=0.0, help="0이면 seed를 바꿔도 거의 같은 답 -> 다수결 효과 없음")
    ap.add_argument("--out", default="poc3_runs")
    a = ap.parse_args()
    if a.log:
        os.makedirs(os.path.dirname(a.log) or ".", exist_ok=True)
        sys.stdout = open(a.log, "w", encoding="utf-8", buffering=1)
    seeds = [int(s) for s in a.seeds.split(",")]
    os.makedirs(a.out, exist_ok=True)
    call_ollama(a.model, "ok", "ok", a.host, 0)  # 모델 로딩
    summary = []
    for ds, path in DATA.items():
        conv = json.load(open(path, encoding="utf-8"))
        n_gold_targets = sum(1 for g in conv["gold_items"] if "target" in g)
        for method, fn in (("E", run_E), ("T", run_T)):
            per_seed = []
            for seed in seeds:
                items, rec = fn(conv, a, seed)
                m = evaluate(items, conv)
                rec.update({"dataset": ds, "model": a.model, "temperature": a.temperature,
                            "items": [i.model_dump() for i in items], "metrics": m})
                json.dump(rec, open(f"{a.out}/{method}_{ds}_s{seed}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                per_seed.append((items, m, rec["seconds"]))
                print(f"done {method} {ds} seed{seed} {rec['seconds']}s recall={m['recall']:.2f} status={m['status_acc']:.2f}", flush=True)
            single = mean_metrics([m for _, m, _ in per_seed])
            pairs = [(per_seed[i][1], per_seed[i + 1][1]) for i in range(0, len(per_seed) - 1, 2)]
            single_agree = round(sum(agreement(x, y) for x, y in pairs) / len(pairs), 3)
            groups = [per_seed[:3], per_seed[3:6]] if len(per_seed) >= 6 else [per_seed[:3]]
            for mv, tag in ((2, "vote2of3"), (1, "union")):
                vms = [evaluate(vote([it for it, _, _ in g], mv), conv) for g in groups]
                row = {"dataset": ds, "method": method, "mode": tag, **mean_metrics(vms), "person_n": n_gold_targets}
                if len(vms) == 2:
                    row["group_agreement"] = round(agreement(vms[0], vms[1]), 3)
                summary.append(row)
            summary.append({"dataset": ds, "method": method, "mode": "single", **single, "person_n": n_gold_targets,
                            "pair_agreement": single_agree,
                            "mean_seconds_per_run": round(sum(s for _, _, s in per_seed) / len(per_seed), 1)})
    json.dump(summary, open(f"{a.out}/summary.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("\ndata method mode      recall status type  person critical hedge items spurious agree  sec")
    for r in summary:
        ag = r.get("pair_agreement", r.get("group_agreement", ""))
        print(f"{r['dataset']:5} {r['method']:6} {r['mode']:9} {r['recall']:.2f}   {r['status_acc']:.2f}   {r['type_acc']:.2f}  "
              f"{r['person_ok']:.1f}/{r['person_n']}  {r['critical_mislabel']:.2f}     {r['hedge_confirmed']:.2f}  {r['items']:.1f}  "
              f"{r['spurious_items']:.1f}     {ag}  {r.get('mean_seconds_per_run', '')}")
    print("ALL DONE")


if __name__ == "__main__":
    main()
