"""주제 분할(core.extractor.segment) 품질 평가 도구: 순수 Python ARI, NMI, 분할 붕괴 감지.

계획서 기준: 주제 묶기는 ARI(Adjusted Rand Index)와 NMI(Normalized Mutual Information)로 평가하고,
한 주제로 뭉개지는 분할 실패(collapse)를 자동 감지해 전체 추출(E)로 폴백할지 판단하는 근거로 쓴다.

실행 예 (저장소 폴더에서):
  python -X utf8 -m eval_tools.run_topic_eval --files data/sample_conversation.json data/heldout_conversation.json --seeds 1,2,3
"""
import argparse
import math
import os
import statistics
import sys
from collections import Counter
from datetime import datetime
from types import SimpleNamespace

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402
from eval_tools import run_eval as RE  # noqa: E402
from eval_tools.common import load, save  # noqa: E402


def _comb2(n):
    return n * (n - 1) // 2


def adjusted_rand_index(gold_labels, pred_labels):
    """외부 라이브러리 없는 정확한 ARI (1.0 = 완전 일치, 0.0 = 무작위/단일 클러스터 붕괴)."""
    n = len(gold_labels)
    if n < 2 or len(pred_labels) != n:
        return 0.0
    table = Counter(zip(gold_labels, pred_labels))
    row_sums = Counter(gold_labels)
    col_sums = Counter(pred_labels)
    sum_comb_ij = sum(_comb2(v) for v in table.values())
    sum_comb_a = sum(_comb2(v) for v in row_sums.values())
    sum_comb_b = sum(_comb2(v) for v in col_sums.values())
    total_comb = _comb2(n)
    if total_comb == 0:
        return 0.0
    expected = (sum_comb_a * sum_comb_b) / total_comb
    max_index = 0.5 * (sum_comb_a + sum_comb_b)
    denom = max_index - expected
    if abs(denom) < 1e-12:
        return 1.0 if sum_comb_ij == max_index else 0.0
    return (sum_comb_ij - expected) / denom


def normalized_mutual_information(gold_labels, pred_labels):
    """외부 라이브러리 없는 정확한 NMI (기하평균/산술평균 중 표준 산술평균 2*MI / (H(G)+H(P)))."""
    n = len(gold_labels)
    if n == 0 or len(pred_labels) != n:
        return 0.0
    table = Counter(zip(gold_labels, pred_labels))
    row_sums = Counter(gold_labels)
    col_sums = Counter(pred_labels)

    def entropy(cnt):
        return -sum((c / n) * math.log(c / n) for c in cnt.values() if c > 0)

    hg, hp = entropy(row_sums), entropy(col_sums)
    if hg + hp == 0:
        return 1.0 if len(row_sums) == len(col_sums) == 1 else 0.0
    mi = 0.0
    for (g, p), c in table.items():
        if c > 0:
            mi += (c / n) * math.log((c * n) / (row_sums[g] * col_sums[p]))
    return max(0.0, min(1.0, (2.0 * mi) / (hg + hp)))


def gold_topic_map(conv):
    """gold_items의 anchor_ids로부터 메시지별 정답 주제 라벨을 만든다(어느 항목에도 없으면 'chitchat')."""
    gmap = {}
    for g in conv.get("gold_items") or []:
        for mid in g.get("anchor_ids") or []:
            gmap.setdefault(mid, g["gid"])
    return {m["id"]: gmap.get(m["id"], "__chitchat__") for m in conv["messages"]}


def score_segmentation(topics, conv):
    gmap = gold_topic_map(conv)
    mids = [m["id"] for m in conv["messages"]]
    pmap = {}
    for idx, t in enumerate(topics):
        for mid in t.get("message_ids") or []:
            pmap.setdefault(mid, f"T{idx}:{t.get('label', '')}")
    for mid in mids:
        pmap.setdefault(mid, "__unassigned__")

    g_all = [gmap[i] for i in mids]
    p_all = [pmap[i] for i in mids]
    item_mids = [i for i in mids if gmap[i] != "__chitchat__"]
    g_it = [gmap[i] for i in item_mids]
    p_it = [pmap[i] for i in item_mids]

    counts = Counter(p_all)
    max_ratio = max(counts.values()) / len(mids) if mids else 0.0
    n_gold = len(set(g_all))
    n_pred = len(set(p_all))
    collapsed = (max_ratio >= 0.65) or (n_gold >= 4 and n_pred <= 2)
    return {
        "ari": round(adjusted_rand_index(g_all, p_all), 3),
        "nmi": round(normalized_mutual_information(g_all, p_all), 3),
        "ari_items_only": round(adjusted_rand_index(g_it, p_it), 3) if len(item_mids) >= 2 else None,
        "nmi_items_only": round(normalized_mutual_information(g_it, p_it), 3) if len(item_mids) >= 2 else None,
        "n_gold_topics": n_gold,
        "n_pred_topics": n_pred,
        "max_cluster_ratio": round(max_ratio, 3),
        "collapsed": collapsed,
        "n_messages": len(mids),
    }


def summarize_topic(records):
    def block(rs):
        return {
            "ari": round(statistics.mean(r["score"]["ari"] for r in rs), 3),
            "nmi": round(statistics.mean(r["score"]["nmi"] for r in rs), 3),
            "ari_items_only": round(statistics.mean(r["score"]["ari_items_only"] for r in rs if r["score"]["ari_items_only"] is not None), 3),
            "nmi_items_only": round(statistics.mean(r["score"]["nmi_items_only"] for r in rs if r["score"]["nmi_items_only"] is not None), 3),
            "n_pred_topics": round(statistics.mean(r["score"]["n_pred_topics"] for r in rs), 2),
            "max_cluster_ratio": round(statistics.mean(r["score"]["max_cluster_ratio"] for r in rs), 3),
            "collapse_rate": round(sum(bool(r["score"]["collapsed"]) for r in rs) / len(rs), 3),
            "seconds": round(statistics.mean(r["seconds"] for r in rs), 2),
        }

    by_scen = {}
    for r in records:
        by_scen.setdefault(r["scenario"], []).append(r)
    return {"overall": block(records), "per_scenario": {s: block(rs) for s, rs in sorted(by_scen.items())}}


def to_md(summary, meta):
    lines = [
        f"# 주제 분할 품질 평가 (ARI · NMI) {meta['started']}",
        "",
        f"- 입력: {meta['source']} · 대화 {len(summary['per_scenario'])}개 · 모델 {meta['model']} · temperature {meta['temperature']} · seed {meta['seeds']}",
        "- 붕괴(collapsed) 기준: 한 주제가 전체 메시지의 65% 이상을 차지하거나(정답 주제 ≥4인데 예측 ≤2) 분할이 뭉개진 경우 → 전체 추출(E)로 폴백 권장.",
        "",
        "## 시나리오별 결과 (seed 평균)",
        "",
        "| 시나리오 | ARI(전체) | NMI(전체) | ARI(항목만) | NMI(항목만) | 예측 주제 수 | 최대 묶음 비율 | 붕괴 비율 | 초 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s, b in summary["per_scenario"].items():
        lines.append(
            f"| {s} | {b['ari']:.3f} | {b['nmi']:.3f} | {b['ari_items_only']:.3f} | {b['nmi_items_only']:.3f} | "
            f"{b['n_pred_topics']:.1f} | {b['max_cluster_ratio']:.3f} | {b['collapse_rate']:.2f} | {b['seconds']:.1f} |"
        )
    o = summary["overall"]
    lines.append(
        f"| **전체 평균** | **{o['ari']:.3f}** | **{o['nmi']:.3f}** | **{o['ari_items_only']:.3f}** | **{o['nmi_items_only']:.3f}** | "
        f"{o['n_pred_topics']:.1f} | {o['max_cluster_ratio']:.3f} | {o['collapse_rate']:.2f} | {o['seconds']:.1f} |"
    )
    lines += ["", "## 남은 일", "", "- 개발 세트 84개가 확정되면 같은 도구로 ARI·NMI와 붕괴 비율을 재측정해 주제 분할 폴백 임계치를 확정한다."]
    return "\n".join(lines) + "\n"


def run_experiment(files, seeds, temperature, out_dir, source, seg_fn=None):
    os.makedirs(out_dir, exist_ok=True)
    args = SimpleNamespace(model=L.MODEL, host=L.HOST, temperature=temperature)
    caller = seg_fn or (lambda conv, seed: E.segment(conv, args, seed))
    records = []
    for f in files:
        conv = load(f)
        sid = conv.get("scenario_id") or os.path.splitext(os.path.basename(f))[0]
        for seed in seeds:
            print(f"{sid} seed {seed} ...", end=" ", flush=True)
            topics, rec = caller(conv, seed)
            sc = score_segmentation(topics, conv)
            rec_row = {"scenario": sid, "seed": seed, "topics": topics, "score": sc,
                       "seconds": rec.get("seconds", 0.0), "unassigned": len(rec.get("unassigned_ids") or [])}
            records.append(rec_row)
            save(rec_row, os.path.join(out_dir, f"{sid}_s{seed}.json"))
            print(f"ARI={sc['ari']:.3f} NMI={sc['nmi']:.3f} 주제={sc['n_pred_topics']} 최대비율={sc['max_cluster_ratio']:.2f} 붕괴={sc['collapsed']} ({rec_row['seconds']}s)", flush=True)
    meta = {"started": os.path.basename(out_dir), "source": source, "files": files,
            "model": L.MODEL, "temperature": temperature, "seeds": seeds}
    summary = summarize_topic(records)
    save({"meta": meta, "summary": summary}, os.path.join(out_dir, "summary.json"))
    with open(os.path.join(out_dir, "summary.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(to_md(summary, meta))
    return summary, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="주제 분할(core.extractor.segment) ARI/NMI 평가")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--model", default=None, help="Ollama 모델 이름 (기본 live_card.MODEL)")
    ap.add_argument("--stratified", type=int, default=0, help="개발 세트에서 주제 대역별 균등 표집 개수 (0=전체)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    if a.model:
        L.MODEL = a.model
    files, source = RE.select_files(a.files, a.final, a.root)
    if not files:
        raise SystemExit("평가할 파일이 없습니다. --files 로 지정하세요.")
    if a.stratified:
        from eval_tools import run_model_eval as RME
        files = RME.stratified_dev_files(files, a.stratified)
        source = f"{source}_strat{len(files)}"
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", "topic_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_experiment(files, seeds, a.temperature, out, source)
    print(open(os.path.join(out, "summary.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
