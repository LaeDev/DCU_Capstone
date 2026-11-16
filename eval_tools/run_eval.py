"""평가 하네스 - 확정 정답(gold)으로 현재 카드 파이프라인의 추출 품질을 잰다.

평가 대상: live_card.extract() (v3 프롬프트 한 번 + R1~R3 규칙 + 중복 제거)
          + 미답 질문 규칙(live_card.unanswered_to, 참여자마다 실행; 같은 근거의 LLM 항목은 규칙 항목으로 대체)
          --no-rule 을 주면 규칙 없이 LLM 추출만 평가한다. 번역·개인화는 평가하지 않는다(보는 사람별 정답이 없음).
채점: poc2_v2.evaluate() 와 같다(근거 id가 겹치는 정답·예측을 짝지음).

입력
  기본           eval_data/split.json 의 dev_ids() 에 해당하는 eval_data/gold/S###.json
                 (split.json 이 아직 없으면 경고 후 gold/ 의 모든 파일)
  --files a b    gold 형식 파일을 직접 지정 (예: sample_conversation.json heldout_conversation.json)
  --final        평가용 30개(test_ids). 최종 평가(14·15주)에 한 번만. 확인 문구를 입력해야 열린다.

실행 예 (저장소 폴더에서)
  python eval_tools/run_eval.py --files sample_conversation.json heldout_conversation.json
  python eval_tools/run_eval.py --seeds 1,2,3 --temperature 0.7
  python eval_tools/run_eval.py --no-rule

출력: eval_runs/<날짜시각>/  시나리오·seed별 JSON(원문 응답, 항목, 규칙 기록, 정답 대조 행), summary.json, summary.md
"""
import argparse
import glob
import json
import os
import statistics
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, REPO)

from common import STATUSES, load, paths, save  # noqa: E402
import live_card as L  # noqa: E402
from poc2_extract import Item  # noqa: E402
from poc2_v2 import evaluate  # noqa: E402

METRICS = ["recall", "status_acc", "type_acc", "person_acc", "critical_mislabel", "hedge_confirmed", "spurious_items", "seconds"]
FINAL_PHRASE = "최종 평가"


# ---------- 입력 ----------
def select_files(files=None, final=False, root=None, confirm=input):
    if files:
        return list(files), "files"
    p = paths(root)
    has_split = os.path.exists(os.path.join(p["root"], "split.json"))
    if final:
        if not has_split:
            raise SystemExit("split.json 이 없어 평가용을 열 수 없습니다 (split.py --make 먼저).")
        ans = confirm(f"평가용 30개를 엽니다. 최종 평가에서 한 번만 써야 합니다. 계속하려면 '{FINAL_PHRASE}'를 입력: ")
        if ans.strip() != FINAL_PHRASE:
            raise SystemExit("취소했습니다.")
        from split import test_ids
        ids = test_ids(root)
        return [os.path.join(p["gold"], s + ".json") for s in ids], "test"
    if has_split:
        from split import dev_ids
        ids = dev_ids(root)
        out = [os.path.join(p["gold"], s + ".json") for s in ids]
        missing = [f for f in out if not os.path.exists(f)]
        if missing:
            print(f"경고: 정답이 아직 없는 개발용 시나리오 {len(missing)}개는 건너뜀", flush=True)
        return [f for f in out if os.path.exists(f)], "dev"
    print("경고: split.json 이 아직 없어 gold/ 의 모든 정답을 씁니다. 100개가 모이면 split.py --make 후 다시 실행하세요.", flush=True)
    return sorted(glob.glob(os.path.join(p["gold"], "S*.json"))), "all-gold"


# ---------- 파이프라인 ----------
def rule_items(msgs, parts):
    """참여자마다 미답 질문 규칙을 돌려 Item 으로 바꾼다. 같은 메시지를 여러 사람이 받으면 한 항목에 모은다."""
    by_mid = {}
    for name, lang in parts.items():
        for r in L.unanswered_to(msgs, name, lang if lang in L.UNANSWERED else "en"):
            mid = r["evidence"][0]
            it = by_mid.get(mid)
            if it is None:
                by_mid[mid] = Item(type="question", status="미결", summary=r["text"], owner=None,
                                   target_users=[name], evidence_ids=[mid], confidence=1.0)
            elif name not in it.target_users:
                it.target_users.append(name)
    return [by_mid[k] for k in sorted(by_mid)]


def run_pipeline(conv, seed=0, temperature=0, use_rule=True):
    msgs = [{"id": m["id"], "user": m["user"], "text": m["text"]} for m in conv["messages"]]
    parts = conv["participants"]
    raw = []
    t = time.time()
    items, _, rules_log = L.extract(msgs, parts, seed=seed, temperature=temperature, raw_out=raw)
    rules = rule_items(msgs, parts) if use_rule else []
    ruled = {e for r in rules for e in r.evidence_ids}
    dropped = [it for it in items if it.evidence_ids and set(it.evidence_ids) <= ruled]
    final = [it for it in items if it not in dropped] + rules
    return {"raw_response": raw[0] if raw else None, "llm_items": [it.model_dump() for it in items],
            "rule_items": [it.model_dump() for it in rules], "dropped_by_rule": [it.model_dump() for it in dropped],
            "rules_log": rules_log, "final_items": final, "seconds": round(time.time() - t, 1)}


# ---------- 집계 ----------
def flat(m):
    return {"recall": m["recall"], "status_acc": m["status_acc"], "type_acc": m["type_acc"],
            "person_acc": (m["person_ok"] / m["person_n"]) if m["person_n"] else None,
            "critical_mislabel": m["critical_mislabel"], "hedge_confirmed": m["hedge_confirmed"],
            "spurious_items": m["spurious_items"]}


def mean_sd(vals):
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, None
    return round(statistics.mean(vals), 3), round(statistics.stdev(vals), 3) if len(vals) > 1 else 0.0


def confusion(rows):
    cols = STATUSES + ["(놓침)"]
    mat = {g: {c: 0 for c in cols} for g in STATUSES}
    for r in rows:
        if r["gold_status"] in mat:
            p = r["pred_status"] if r["pred_status"] in cols else "(놓침)"
            mat[r["gold_status"]][p] += 1
    return mat


def summarize(records):
    """records: [{scenario, creator, seed, metrics(flat), rows, seconds}]"""
    def block(recs):
        out = {}
        for k in METRICS:
            mu, sd = mean_sd([r["seconds"] if k == "seconds" else r["metrics"][k] for r in recs])
            out[k] = {"mean": mu, "sd": sd}
        return out
    by_seed = {}
    for r in records:
        by_seed.setdefault(r["seed"], []).append(r)
    # seed마다 시나리오 평균을 낸 뒤, seed 간 평균·표준편차 (seed 간 흔들림을 보이기 위해)
    seed_means = {s: {k: mean_sd([x["seconds"] if k == "seconds" else x["metrics"][k] for x in rs])[0] for k in METRICS}
                  for s, rs in by_seed.items()}
    overall = {k: dict(zip(("mean", "sd"), mean_sd([v[k] for v in seed_means.values()]))) for k in METRICS}
    by_scen, by_creator = {}, {}
    for r in records:
        by_scen.setdefault(r["scenario"], []).append(r)
        by_creator.setdefault(r.get("creator") or "(미상)", []).append(r)
    rows = [row for r in records for row in r["rows"]]
    return {"n_scenarios": len(by_scen), "seeds": sorted(by_seed), "gold_items": sum(len(r["rows"]) for r in by_seed[min(by_seed)]),
            "overall": overall, "per_seed": seed_means,
            "per_scenario": {s: block(rs) for s, rs in sorted(by_scen.items())},
            "per_creator": {c: block(rs) for c, rs in sorted(by_creator.items())},
            "status_confusion": confusion(rows)}


def fmt(v):
    return "-" if v is None else (f"{v:.2f}" if isinstance(v, float) else str(v))


def to_md(summary, meta):
    L_ = [f"# 평가 결과 {meta['started']}", "",
          f"- 입력: {meta['source']} · 시나리오 {summary['n_scenarios']}개 · 정답 항목 {summary['gold_items']}개",
          f"- 모델 {meta['model']} · temperature {meta['temperature']} · seed {meta['seeds']} · 미답 질문 규칙 {'켬' if meta['use_rule'] else '끔'}",
          "- 값은 seed마다 시나리오 평균을 낸 뒤 seed 간 평균 ± 표준편차. 치명적 오표시·흐리는 표현→확정·불필요 항목은 시나리오당 개수.", "",
          "## 전체", "", "| 지표 | 평균 | 표준편차 |", "|---|---|---|"]
    for k in METRICS:
        o = summary["overall"][k]
        L_.append(f"| {k} | {fmt(o['mean'])} | {fmt(o['sd'])} |")
    L_ += ["", "## 시나리오별 (seed 평균)", "", "| 시나리오 | " + " | ".join(METRICS) + " |", "|---" * (len(METRICS) + 1) + "|"]
    for s, b in summary["per_scenario"].items():
        L_.append(f"| {s} | " + " | ".join(fmt(b[k]["mean"]) for k in METRICS) + " |")
    L_ += ["", "## 작성자별 (seed 평균)", "", "| 작성자 | " + " | ".join(METRICS) + " |", "|---" * (len(METRICS) + 1) + "|"]
    for c, b in summary["per_creator"].items():
        L_.append(f"| {c} | " + " | ".join(fmt(b[k]["mean"]) for k in METRICS) + " |")
    cols = STATUSES + ["(놓침)"]
    L_ += ["", "## 상태 혼동 행렬 (행 = 정답, 열 = 예측, 모든 seed 합)", "", "| 정답 \\ 예측 | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for g, row in summary["status_confusion"].items():
        L_.append(f"| {g} | " + " | ".join(str(row[c]) for c in cols) + " |")
    return "\n".join(L_) + "\n"


# ---------- 실행 ----------
def run(files, seeds, temperature, use_rule, out_dir, source, pipeline=run_pipeline):
    os.makedirs(out_dir, exist_ok=True)
    records = []
    for f in files:
        conv = load(f)
        sid = conv.get("scenario_id") or os.path.splitext(os.path.basename(f))[0]
        for seed in seeds:
            print(f"{sid} seed {seed} ...", end=" ", flush=True)
            try:
                res = pipeline(conv, seed=seed, temperature=temperature, use_rule=use_rule)
            except Exception as e:  # 한 시나리오 실패로 전체를 멈추지 않는다
                print(f"실패: {e}", flush=True)
                save({"scenario": sid, "seed": seed, "error": str(e)}, os.path.join(out_dir, f"{sid}_s{seed}.json"))
                continue
            m = evaluate(res["final_items"], conv)
            rec = {"scenario": sid, "creator": conv.get("creator"), "seed": seed, "metrics": flat(m),
                   "rows": m["rows"], "seconds": res["seconds"]}
            records.append(rec)
            dump = {k: v for k, v in res.items() if k != "final_items"}
            dump.update({"scenario": sid, "file": f, "seed": seed, "temperature": temperature, "use_rule": use_rule,
                         "final_items": [it.model_dump() for it in res["final_items"]], "metrics": m})
            save(dump, os.path.join(out_dir, f"{sid}_s{seed}.json"))
            print(f"상태 {m['status_acc']:.2f} · recall {m['recall']:.2f} · 치명 {m['critical_mislabel']} · {res['seconds']}초", flush=True)
    if not records:
        raise SystemExit("성공한 실행이 없습니다.")
    meta = {"started": os.path.basename(out_dir), "source": source, "files": files, "model": L.MODEL,
            "temperature": temperature, "seeds": seeds, "use_rule": use_rule}
    summary = summarize(records)
    save({"meta": meta, "summary": summary}, os.path.join(out_dir, "summary.json"))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_md(summary, meta))
    return summary, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="확정 정답으로 카드 파이프라인 추출 품질 평가")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--final", action="store_true", help="평가용 30개 (최종 평가에서 한 번만)")
    ap.add_argument("--seeds", default="0", help="쉼표로 구분 (기본 0 = 카드와 같은 설정)")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--no-rule", action="store_true", help="미답 질문 규칙 끄기")
    ap.add_argument("--out", default=None, help="출력 폴더 (기본 eval_runs/<날짜시각>)")
    ap.add_argument("--root", default=None, help="eval_data 위치 (테스트용)")
    a = ap.parse_args(argv)
    files, source = select_files(a.files, a.final, a.root)
    if not files:
        raise SystemExit("평가할 정답 파일이 없습니다. --files 로 지정하거나 eval_data/gold/ 를 채우세요.")
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", datetime.now().strftime("%Y%m%d_%H%M%S"))
    summary, _ = run(files, seeds, a.temperature, not a.no_rule, out, source)
    print(open(os.path.join(out, "summary.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
