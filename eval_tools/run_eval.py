"""평가 하네스 - 확정 정답(gold)으로 현재 카드 파이프라인의 추출 품질을 잰다.

평가 대상: core.live_card.extract() (v3 프롬프트 한 번 + R1~R13 규칙 + 중복 제거)
          + 미답 질문 규칙(core.live_card.unanswered_to, 참여자마다 실행; 같은 근거의 LLM 항목은 규칙 항목으로 대체)
          --no-rule 을 주면 규칙 없이 LLM 추출만 평가한다. 번역·개인화는 평가하지 않는다(보는 사람별 정답이 없음).
채점: core.extractor.evaluate() 와 같다(근거 id가 겹치는 정답·예측을 짝지음).

입력
  기본           eval_data/split.json 의 dev_ids() 에 해당하는 eval_data/gold/S###.json
                 (split.json 이 아직 없으면 경고 후 gold/ 의 모든 파일)
  --files a b    gold 형식 파일을 직접 지정 (예: data/sample_conversation.json data/heldout_conversation.json)
  --final        평가용 30개(test_ids). 최종 평가(14·15주)에 한 번만. 확인 문구를 입력해야 열린다.

다수결(--vote): seed를 앞에서부터 3개씩 묶어 묶음마다 core.extractor.vote()로 합친다
  (근거 id 자카드 0.3 이상이면 같은 항목, 2표 이상만 남김, 상태 동률은 확인 필요>미결>보류>확정).
  미답 질문 규칙은 다수결 뒤에 한 번 적용한다. 묶음 안 seed 하나라도 실패하면 그 묶음 전체를 실패로 기록한다.
조건 비교(--compare): temperature마다 seed별 LLM 호출을 한 번만 하고, 같은 출력으로
  단일/다수결 × 규칙 켬/끔을 모두 채점한다(짝지은 비교). 결과는 조건별 하위 폴더 + compare.md.

실행 예 (저장소 폴더에서)
  python -X utf8 -m eval_tools.run_eval --files data/sample_conversation.json data/heldout_conversation.json
  python eval_tools/run_eval.py --seeds 1,2,3 --temperature 0.7
  python eval_tools/run_eval.py --no-rule
  python eval_tools/run_eval.py --seeds 1,2,3,4,5,6 --temperature 0.7 --vote
  python eval_tools/run_eval.py --seeds 1,2,3 --compare --temperatures 0,0.7

출력: eval_runs/<날짜시각>/  시나리오·seed별 JSON(원문 응답, 항목, 규칙 기록, 정답 대조 행), summary.json, summary.md
"""
import argparse
import copy
import glob
import hashlib
import json
import os
import statistics
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402
from core.extractor import Item, evaluate, vote  # noqa: E402
from eval_tools.common import STATUSES, load, paths, save  # noqa: E402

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
        from eval_tools.split import test_ids
        ids = test_ids(root)
        return [os.path.join(p["gold"], s + ".json") for s in ids], "test"
    if has_split:
        from eval_tools.split import dev_ids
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


def messages(conv):
    out = []
    for m in conv["messages"]:
        mo = {"id": m["id"], "user": m["user"], "text": m["text"]}
        if m.get("reply_to") is not None:
            mo["reply_to"] = m["reply_to"]
        out.append(mo)
    return out


def llm_stage(conv, seed, temperature, cache=None):
    """live_card.extract() 한 번. cache(dict)를 주면 같은 (대화, seed, temperature)는 다시 부르지 않는다."""
    msgs = messages(conv)
    key = (hashlib.sha1(json.dumps([msgs, conv["participants"]], ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
           seed, temperature)
    if cache is None or key not in cache:
        raw, t = [], time.time()
        items, _, rules_log = L.extract(msgs, conv["participants"], seed=seed, temperature=temperature, raw_out=raw)
        st = {"raw": raw[0] if raw else None, "items": items, "rules_log": rules_log, "seconds": round(time.time() - t, 1)}
        if cache is None:
            return st
        cache[key] = st
    return copy.deepcopy(cache[key])  # 조건마다 항목을 따로 쓰도록 복사


def finish(items, conv, use_rule):
    """미답 질문 규칙: 같은 근거의 LLM 항목을 규칙 항목으로 대체하고, 넓은 항목에 섞인 미답 질문 근거를 뺀다."""
    msgs = messages(conv)
    rules = rule_items(msgs, conv["participants"]) if use_rule else []
    ruled = {e for r in rules for e in r.evidence_ids}
    rule_targets = {}
    for r in rules:
        for e in r.evidence_ids:
            rule_targets.setdefault(e, set()).update(t.lower() for t in r.target_users)
    spk = {m["id"]: m["user"] for m in msgs}
    dropped, kept = [], []
    for it in items:
        ev = it.evidence_ids
        is_ruled_q = (it.type == "question" and ev and min(ev) in rule_targets
                      and (not it.target_users or any(t.lower() in rule_targets[min(ev)] for t in it.target_users)))
        if (ev and set(ev) <= ruled) or is_ruled_q:
            dropped.append(it)
            continue
        if len(ev) >= 4 and ruled & set(ev):
            rem = [e for e in ev if e == min(ev) or e not in ruled]
            if rem and not (it.status == "확정" and it.type in ("decision", "question") and len({spk[e] for e in rem if e in spk}) < 2):
                it = it.model_copy(update={"evidence_ids": rem})
        kept.append(it)
    return {"llm_items": [it.model_dump() for it in items], "rule_items": [it.model_dump() for it in rules],
            "dropped_by_rule": [it.model_dump() for it in dropped],
            "final_items": kept + rules}


def run_pipeline(conv, seed=0, temperature=0, use_rule=True, cache=None):
    st = llm_stage(conv, seed, temperature, cache)
    res = finish(st["items"], conv, use_rule)
    res.update(raw_response=st["raw"], rules_log=st["rules_log"], seconds=st["seconds"])
    return res


def run_vote(conv, seeds, temperature=0, use_rule=True, cache=None):
    """seed마다 추출(R1~R3 포함) -> 다수결 -> 미답 질문 규칙. 시간은 seed들의 합(실제 비용)."""
    sts = [llm_stage(conv, s, temperature, cache) for s in seeds]
    res = finish(vote([st["items"] for st in sts], 2), conv, use_rule)
    res.update(raw_response=[st["raw"] for st in sts], rules_log=[st["rules_log"] for st in sts],
               per_seed_llm_items={str(s): [it.model_dump() for it in st["items"]] for s, st in zip(seeds, sts)},
               seconds=round(sum(st["seconds"] for st in sts), 1))
    return res


def vote_groups(seeds):
    if len(seeds) < 3 or len(seeds) % 3:
        raise SystemExit("다수결은 seed를 3개씩 묶습니다. --seeds 를 3의 배수 개(예: 1,2,3 또는 1,2,3,4,5,6)로 주세요.")
    return [seeds[i:i + 3] for i in range(0, len(seeds), 3)]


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
    err_note = f" · 실패/스키마 오류 {meta['errors']}건/{meta['attempted']}건" if meta.get("errors") else ""
    L_ = [f"# 평가 결과 {meta['started']}", "",
          f"- 입력: {meta['source']} · 시나리오 {summary['n_scenarios']}개 · 정답 항목 {summary['gold_items']}개{err_note}",
          f"- 모델 {meta['model']} · temperature {meta['temperature']} · seed {meta['seeds']} · 미답 질문 규칙 {'켬' if meta['use_rule'] else '끔'}"
          + (" · 다수결(seed 3개 묶음, 2표 이상)" if meta.get("vote") else ""),
          ("- 값은 다수결 묶음마다 시나리오 평균을 낸 뒤 묶음 간 평균 ± 표준편차. seconds는 묶음의 seed 3개 합." if meta.get("vote")
           else "- 값은 seed마다 시나리오 평균을 낸 뒤 seed 간 평균 ± 표준편차.")
          + " 치명적 오표시·흐리는 표현→확정·불필요 항목은 시나리오당 개수.", "",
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
def run(files, seeds, temperature, use_rule, out_dir, source, pipeline=None, vote=False, cache=None):
    """vote=True 면 seed를 3개씩 묶어 묶음마다 다수결 한 번. 기록의 seed 자리에는 '1-2-3' 같은 묶음 이름이 들어간다."""
    os.makedirs(out_dir, exist_ok=True)
    if vote:
        units = [("-".join(map(str, g)), {"seeds": g}) for g in vote_groups(seeds)]
        pipeline = pipeline or run_vote
    else:
        units = [(s, {"seed": s}) for s in seeds]
        pipeline = pipeline or run_pipeline
    records, errors = [], 0
    for f in files:
        conv = load(f)
        sid = conv.get("scenario_id") or os.path.splitext(os.path.basename(f))[0]
        for seed, kw in units:
            print(f"{sid} {'다수결 ' if vote else ''}seed {seed} ...", end=" ", flush=True)
            try:
                res = pipeline(conv, temperature=temperature, use_rule=use_rule, cache=cache, **kw)
            except Exception as e:  # 한 시나리오 실패로 전체를 멈추지 않는다
                errors += 1
                print(f"실패: {e}", flush=True)
                save({"scenario": sid, "seed": seed, "error": str(e)}, os.path.join(out_dir, f"{sid}_s{seed}.json"))
                continue
            m = evaluate(res["final_items"], conv)
            rec = {"scenario": sid, "creator": conv.get("creator"), "seed": seed, "metrics": flat(m),
                   "rows": m["rows"], "seconds": res["seconds"]}
            records.append(rec)
            dump = {k: v for k, v in res.items() if k != "final_items"}
            dump.update({"scenario": sid, "file": f, "seed": seed, "temperature": temperature, "use_rule": use_rule, "vote": vote,
                         "final_items": [it.model_dump() for it in res["final_items"]], "metrics": m})
            save(dump, os.path.join(out_dir, f"{sid}_s{seed}.json"))
            print(f"상태 {m['status_acc']:.2f} · recall {m['recall']:.2f} · 치명 {m['critical_mislabel']} · {res['seconds']}초", flush=True)
    if not records:
        raise SystemExit("성공한 실행이 없습니다.")
    meta = {"started": os.path.basename(out_dir), "source": source, "files": files, "model": L.MODEL,
            "temperature": temperature, "seeds": seeds, "use_rule": use_rule, "vote": vote,
            "attempted": len(files) * len(units), "succeeded": len(records), "errors": errors}
    summary = summarize(records)
    save({"meta": meta, "summary": summary}, os.path.join(out_dir, "summary.json"))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_md(summary, meta))
    return summary, meta


COMPARE_METRICS = ["status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "spurious_items", "seconds"]


def compare(files, seeds, temperatures, out_dir, source):
    """temperature마다 seed별 LLM 호출은 한 번. 같은 출력으로 단일/다수결 × 규칙 켬/끔을 채점한다."""
    with_vote = len(seeds) >= 3 and len(seeds) % 3 == 0
    cache, rows = {}, []
    for t in temperatures:
        for v in ([False, True] if with_vote else [False]):
            for rule in (True, False):
                name = f"t{t}_{'vote' if v else 'single'}_{'rule' if rule else 'norule'}"
                print(f"\n== {name} ==", flush=True)
                s, _ = run(files, seeds, t, rule, os.path.join(out_dir, name), source, vote=v, cache=cache)
                rows.append({"condition": name, "temperature": t, "vote": v, "use_rule": rule, "overall": s["overall"]})
    meta = {"started": os.path.basename(out_dir), "source": source, "files": files, "model": L.MODEL,
            "seeds": seeds, "temperatures": temperatures, "llm_calls": len(cache)}
    save({"meta": meta, "rows": rows}, os.path.join(out_dir, "compare.json"))
    L_ = [f"# 조건 비교 {meta['started']}", "",
          f"- 입력: {source} · 파일 {len(files)}개 · 모델 {L.MODEL} · seed {seeds} · LLM 호출 {len(cache)}번",
          "- 같은 temperature 안의 조건은 모두 같은 LLM 출력을 쓴다(규칙·다수결 효과만 비교되는 짝지은 비교).",
          "- 단일: seed 간 평균 ± 표준편차. 다수결: seed 3개 묶음 간 평균 ± 표준편차, seconds는 묶음의 seed 합."]
    if 0 in temperatures:
        L_.append("- temperature 0에서는 seed를 바꿔도 답이 거의 같아 다수결 효과가 작다.")
    if not with_vote:
        L_.append("- seed 수가 3의 배수가 아니라 다수결 조건은 뺐다.")
    L_ += ["",
          "| 조건 | temperature | 방식 | 미답 규칙 | " + " | ".join(COMPARE_METRICS) + " |", "|---" * (len(COMPARE_METRICS) + 4) + "|"]
    for r in rows:
        cells = []
        for k in COMPARE_METRICS:
            o = r["overall"][k]
            cells.append(fmt(o["mean"]) + ("" if o["sd"] in (None, 0.0) else f" ± {fmt(o['sd'])}"))
        L_.append(f"| {r['condition']} | {r['temperature']} | {'다수결' if r['vote'] else '단일'} | {'켬' if r['use_rule'] else '끔'} | "
                  + " | ".join(cells) + " |")
    with open(os.path.join(out_dir, "compare.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(L_) + "\n")
    return rows, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="확정 정답으로 카드 파이프라인 추출 품질 평가")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--final", action="store_true", help="평가용 30개 (최종 평가에서 한 번만)")
    ap.add_argument("--seeds", default="0", help="쉼표로 구분 (기본 0 = 카드와 같은 설정)")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--no-rule", action="store_true", help="미답 질문 규칙 끄기")
    ap.add_argument("--vote", action="store_true", help="seed 3개씩 묶어 다수결 (seed 수는 3의 배수)")
    ap.add_argument("--compare", action="store_true", help="단일/다수결 × 규칙 켬/끔 × temperature 비교표")
    ap.add_argument("--temperatures", default="0,0.7", help="--compare 에서 쓸 temperature 목록")
    ap.add_argument("--out", default=None, help="출력 폴더 (기본 eval_runs/<날짜시각>)")
    ap.add_argument("--root", default=None, help="eval_data 위치 (테스트용)")
    ap.add_argument("--model", default=None, help="Ollama 모델 이름 (기본 live_card.MODEL)")
    ap.add_argument("--ids", default=None, help="평가할 시나리오 ID 쉼표 구분 필터 (개발용 부분집합 선별)")
    ap.add_argument("--think", action="store_true", help="Qwen3 등 thinking 지원 모델에서 think=True 활성화")
    a = ap.parse_args(argv)
    if a.model:
        L.MODEL = a.model
    if a.think:
        E.THINK = True
    files, source = select_files(a.files, a.final, a.root)
    if a.ids:
        want = {x.strip() for x in a.ids.split(",") if x.strip()}
        files = [f for f in files if os.path.splitext(os.path.basename(f))[0] in want]
        source = f"{source}({len(files)})"
    if not files:
        raise SystemExit("평가할 정답 파일이 없습니다. --files 로 지정하거나 eval_data/gold/ 를 채우세요.")
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", datetime.now().strftime("%Y%m%d_%H%M%S"))
    if a.compare:
        compare(files, seeds, [float(x) for x in a.temperatures.split(",") if x.strip()], out, source)
        print(open(os.path.join(out, "compare.md"), encoding="utf-8").read())
        print(f"저장: {out}")
        return
    if a.vote and a.temperature == 0:
        print("경고: temperature 0에서는 seed를 바꿔도 답이 거의 같아 다수결 효과가 작습니다 (예: --temperature 0.7).", flush=True)
    summary, _ = run(files, seeds, a.temperature, not a.no_rule, out, source, vote=a.vote)
    print(open(os.path.join(out, "summary.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
