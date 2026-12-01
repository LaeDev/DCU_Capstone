"""다중 로컬 LLM(모델 계열·파라미터 크기별) 비교 평가 하네스.

개발 세트(dev_ids) 또는 지정 파일에서 여러 Ollama 모델을 같은 조건으로 돌려
정확도·치명적 오표시·완곡 표현 오판·스키마 오류·VRAM·속도를 비교한다.

실행 예 (저장소 폴더에서):
  python -X utf8 eval_tools/run_model_eval.py --models qwen3:8b,qwen3:4b,gemma3:4b,llama3.1:8b,qwen2.5:7b,exaone3.5:7.8b,gemma3:12b --stratified 24 --seeds 1
  python -X utf8 eval_tools/run_model_eval.py --models qwen3:8b,gemma3:12b --seeds 1 --out eval_runs/models_dev84
"""
import argparse
import os
import re
import sys
import time
from datetime import datetime

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if __package__ in (None, ""):
    sys.path.insert(0, REPO)

from core import extractor as E  # noqa: E402
from core import live_card as L  # noqa: E402
from eval_tools import run_eval as RE  # noqa: E402
from eval_tools.common import load, save  # noqa: E402

COLS = ["status_acc", "critical_mislabel", "hedge_confirmed", "recall", "type_acc", "person_acc", "spurious_items", "seconds"]


def safe_name(model):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", model)


def stratified_dev_files(files, limit):
    """6개 주제 대역(S001-020, ..., S101-120)에서 고르게 limit개를 뽑는다(결정적 순서)."""
    if not limit or limit >= len(files):
        return list(files)
    buckets = {}
    for f in sorted(files):
        base = os.path.splitext(os.path.basename(f))[0]
        m = re.match(r"S(\d+)$", base)
        b = (int(m.group(1)) - 1) // 20 if m else 99
        buckets.setdefault(b, []).append(f)
    out = []
    idx = 0
    keys = sorted(buckets)
    while len(out) < limit:
        added = False
        for k in keys:
            if idx < len(buckets[k]) and len(out) < limit:
                out.append(buckets[k][idx])
                added = True
        if not added:
            break
        idx += 1
    return sorted(out)


def query_ollama_ps(host):
    """현재 Ollama에 로드된 모델의 크기·VRAM 점유 정보를 반환한다."""
    try:
        r = requests.get(f"{host}/api/ps", timeout=5)
        r.raise_for_status()
        out = {}
        for m in r.json().get("models") or []:
            size_gb = round((m.get("size") or 0) / (1024 ** 3), 2)
            vram_gb = round((m.get("size_vram") or 0) / (1024 ** 3), 2)
            out[m.get("name", "")] = {"size_gb": size_gb, "vram_gb": vram_gb,
                                      "gpu_pct": round(100 * vram_gb / size_gb) if size_gb else 0}
        return out
    except Exception:  # noqa: BLE001
        return {}


def warmup_model(model, host):
    t = time.time()
    try:
        E.call_ollama(model, "Reply with empty items JSON.", "ok", host, 0, E.Result3, 0)
        return round(time.time() - t, 1), query_ollama_ps(host).get(model)
    except Exception:  # noqa: BLE001
        return round(time.time() - t, 1), query_ollama_ps(host).get(model)


def to_md(rows, meta):
    lines = [
        f"# 다중 모델 비교 평가 {meta['started']}",
        "",
        f"- 입력: {meta['source']} · 시나리오 {meta['n_files']}개 · temperature {meta['temperature']} · seed {meta['seeds']} · 미답 질문 규칙 {'켬' if meta['use_rule'] else '끔'}",
        "- 모델 교체 시 이전 모델을 VRAM에서 언로드한 뒤 워밍업 1회를 거쳐 순수 추론 시간을 측정했다.",
        "- 채택 우선순위: (1) 치명적 오표시(`critical_mislabel`)·완곡 표현 확정(`hedge_confirmed`) 최소, (2) `status_acc`·`recall`·`person_acc` 최대, (3) 8GB VRAM 실용 응답 시간.",
        "",
        "| 모델 | VRAM(GB) / GPU% | 성공/시도 | " + " | ".join(COLS) + " |",
        "|---|---|---|" + "---|" * len(COLS),
    ]
    for r in rows:
        ps = r.get("ps") or {}
        vram = f"{ps['vram_gb']:.1f}/{ps['size_gb']:.1f} ({ps['gpu_pct']}%)" if ps.get("size_gb") else "-"
        ok_str = f"{r['succeeded']}/{r['attempted']}"
        if r.get("overall"):
            cells = []
            for k in COLS:
                o = r["overall"][k]
                cells.append(RE.fmt(o["mean"]) + ("" if o["sd"] in (None, 0.0) else f" ± {RE.fmt(o['sd'])}"))
        else:
            cells = ["-"] * len(COLS)
        lines.append(f"| `{r['model']}` | {vram} | {ok_str} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def run_models(models, files, seeds, temperature, use_rule, out_dir, source, resume=False, unload=True, warmup=True):
    os.makedirs(out_dir, exist_ok=True)
    orig_model = L.MODEL
    rows = []
    prev = None
    try:
        for m in models:
            sub = os.path.join(out_dir, safe_name(m))
            sum_path = os.path.join(sub, "summary.json")
            if resume and os.path.exists(sum_path):
                cached = load(sum_path)
                meta_c, sum_c = cached["meta"], cached["summary"]
                rows.append({"model": m, "ps": cached.get("ps"), "warmup_sec": cached.get("warmup_sec"),
                             "attempted": meta_c.get("attempted", len(files) * len(seeds)),
                             "succeeded": meta_c.get("succeeded", len(files) * len(seeds)),
                             "errors": meta_c.get("errors", 0), "overall": sum_c["overall"]})
                print(f"\n== {m} (캐시 재사용) ==", flush=True)
                continue
            if unload and prev:
                E.unload_model(prev, L.HOST)
            L.MODEL = m
            print(f"\n== 모델: {m} ==", flush=True)
            warm_s, ps = warmup_model(m, L.HOST) if warmup else (0.0, None)
            if ps:
                print(f"워밍업 {warm_s}s · VRAM {ps['vram_gb']}/{ps['size_gb']}GB ({ps['gpu_pct']}% GPU)", flush=True)
            try:
                summary, meta_m = RE.run(files, seeds, temperature, use_rule, sub, source)
                row = {"model": m, "ps": ps, "warmup_sec": warm_s,
                       "attempted": meta_m["attempted"], "succeeded": meta_m["succeeded"],
                       "errors": meta_m["errors"], "overall": summary["overall"]}
                save({"meta": meta_m, "summary": summary, "ps": ps, "warmup_sec": warm_s}, sum_path)
            except SystemExit as e:
                print(f"모델 {m} 전체 실패: {e}", flush=True)
                row = {"model": m, "ps": ps, "warmup_sec": warm_s,
                       "attempted": len(files) * len(seeds), "succeeded": 0,
                       "errors": len(files) * len(seeds), "overall": None, "error": str(e)}
            rows.append(row)
            prev = m
    finally:
        if unload and prev:
            E.unload_model(prev, L.HOST)
        L.MODEL = orig_model
    meta = {"started": os.path.basename(out_dir), "source": source, "n_files": len(files),
            "files": [os.path.basename(f) for f in files], "models": models,
            "temperature": temperature, "seeds": seeds, "use_rule": use_rule}
    save({"meta": meta, "rows": rows}, os.path.join(out_dir, "models.json"))
    md = to_md(rows, meta)
    with open(os.path.join(out_dir, "models.md"), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    return rows, meta


def main(argv=None):
    ap = argparse.ArgumentParser(description="다중 로컬 Ollama 모델 비교 평가")
    ap.add_argument("--models", required=True, help="쉼표로 구분한 모델 목록 (예: qwen3:8b,gemma3:4b,llama3.1:8b)")
    ap.add_argument("--files", nargs="+", help="gold 형식 파일 직접 지정")
    ap.add_argument("--stratified", type=int, default=0, help="개발 세트에서 주제 대역별 균등 표집 개수 (0=전체)")
    ap.add_argument("--seeds", default="1", help="쉼표로 구분 (기본 1)")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--no-rule", action="store_true")
    ap.add_argument("--resume", action="store_true", help="이미 완료된 모델 하위 폴더는 건너뜀")
    ap.add_argument("--out", default=None)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    files, source = RE.select_files(a.files, False, a.root)
    if not files:
        raise SystemExit("평가할 정답 파일이 없습니다.")
    if a.stratified:
        files = stratified_dev_files(files, a.stratified)
        source = f"{source}_strat{len(files)}"
    models = [x.strip() for x in a.models.split(",") if x.strip()]
    seeds = [int(x) for x in a.seeds.split(",") if x.strip()]
    out = a.out or os.path.join(REPO, "eval_runs", "models_" + datetime.now().strftime("%Y%m%d_%H%M%S"))
    run_models(models, files, seeds, a.temperature, not a.no_rule, out, source, resume=a.resume)
    print(open(os.path.join(out, "models.md"), encoding="utf-8").read())
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
