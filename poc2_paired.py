"""저장된 원문 응답(poc2_runs/{A,B,E}_*_r{1,2}.json)에 후처리 규칙을 사후 적용해 규칙의 순수 효과를 계산한다.
같은 모델 출력 위에서 규칙 전/후를 비교하므로, 모델의 실행 간 변동이 섞이지 않는다.
실행: python poc2_paired.py
"""
import json, sys
sys.stdout.reconfigure(encoding="utf-8")
from poc2_extract import Item
from poc2_v2 import apply_rules, evaluate, DATA

KEYS = ["recall", "status_acc", "type_acc", "person_ok", "person_n", "critical_mislabel", "hedge_confirmed",
        "no_evidence_items", "items", "spurious_items"]
out, per = [], []
for cond in "ABE":
    for ds in ("dev", "held"):
        conv = json.load(open(DATA[ds], encoding="utf-8"))
        agg = {"raw": [], "rules": []}
        logs = []
        for rep in (1, 2):
            r = json.load(open(f"poc2_runs/{cond}_{ds}_r{rep}.json", encoding="utf-8"))
            raw = [Item(**d) for d in r["parsed_items_before_rules"]]
            m0 = evaluate(raw, conv)
            its = [Item(**d) for d in r["parsed_items_before_rules"]]
            log = apply_rules(its, conv)
            m1 = evaluate(its, conv)
            agg["raw"].append(m0); agg["rules"].append(m1); logs.append(log)
            per.append({"cond": cond, "ds": ds, "rep": rep, "rules_log": log,
                        "raw_status": [(x["gid"], x["pred_status"]) for x in m0["rows"]],
                        "rules_status": [(x["gid"], x["pred_status"]) for x in m1["rows"]]})
        for mode in ("raw", "rules"):
            ms = agg[mode]
            row = {"cond": cond, "ds": ds, "mode": mode}
            for k in KEYS:
                row[k] = round(sum(m[k] for m in ms) / 2, 2)
            row["person_filled"] = "+".join(m["person_filled"] for m in ms)
            out.append(row)
json.dump({"means_over_2_repeats": out, "per_run": per}, open("poc2_runs/paired.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("cond ds   mode  recall status type  person_ok/n  person_filled(r1+r2) no_evid crit hedge items spurious")
for r in out:
    print(f"{r['cond']:4} {r['ds']:5} {r['mode']:5} {r['recall']:.2f}  {r['status_acc']:.2f}   {r['type_acc']:.2f}  {r['person_ok']}/{r['person_n']}        {r['person_filled']:9}        {r['no_evidence_items']}      {r['critical_mislabel']}    {r['hedge_confirmed']}     {r['items']}   {r['spurious_items']}")
print()
for p in per:
    if p["rules_log"]:
        print(p["cond"], p["ds"], "r%d" % p["rep"], p["rules_log"])