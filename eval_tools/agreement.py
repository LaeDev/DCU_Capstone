"""교차 정답 표시의 일치도(플라이스 카파)를 계산하고, 불일치 목록을 만들고, 정답 파일을 확정한다.

1) 일치도:  python eval_tools/agreement.py
   -> 항목 종류(type)·상태(status)·대상(target)별 카파, 관측 일치율, 우연 일치율
   -> eval_data/disagreements.csv (두 표시자의 값이 다른 칸, adjudicated_value는 비어 있음)
2) 조정:   disagreements.csv를 eval_data/adjudication.csv로 복사해 adjudicated_value를 팀이 합의해 채운다.
3) 확정:   python eval_tools/agreement.py --merge
   -> 일치한 값 또는 조정 값으로 eval_data/gold/<시나리오>.json 생성 (poc2 평가기와 같은 형식)
"""
import argparse
import csv
import os
import sys
from collections import Counter

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval_tools.common import NO_TARGET, label_files, load, paths, save, scenario_ids  # noqa: E402

FIELDS = ["type", "status", "target"]


def fleiss_kappa(table):
    """table: 항목별 범주 빈도 행렬(각 행의 합 = 표시자 수 n). 반환: (kappa, 관측 일치율, 우연 일치율)"""
    N = len(table)
    n = sum(table[0])
    if N == 0 or n < 2 or any(sum(r) != n for r in table):
        raise ValueError("모든 항목의 표시자 수가 같고 2명 이상이어야 함")
    k = len(table[0])
    p = [sum(r[j] for r in table) / (N * n) for j in range(k)]
    P_i = [(sum(c * c for c in r) - n) / (n * (n - 1)) for r in table]
    Pbar = sum(P_i) / N
    Pe = sum(x * x for x in p)
    kappa = None if Pe >= 1 else (Pbar - Pe) / (1 - Pe)
    return kappa, Pbar, Pe


def collect(root=None):
    """시나리오별 {gid: {field: [표시자별 값]}} 와 표시자 이름 목록"""
    p = paths(root)
    data = {}
    for sid in scenario_ids(root):
        labs = [load(f) for f in label_files(sid, root)]
        if len(labs) < 2:
            continue
        s = load(os.path.join(p["scen"], sid + ".json"))
        rows = {}
        for it in s["items"]:
            g = it["gid"]
            vals = {fld: [] for fld in FIELDS}
            who = []
            for lab in labs:
                v = lab["labels"].get(g)
                if v is None:
                    break
                who.append(lab["annotator"])
                for fld in FIELDS:
                    vals[fld].append((v.get(fld) or NO_TARGET) if fld == "target" else v.get(fld))
            else:
                rows[g] = {"values": vals, "annotators": who}
        data[sid] = {"scenario": s, "rows": rows}
    return data


def kappa_report(data):
    out = {}
    for fld in FIELDS:
        items = [r["values"][fld] for d in data.values() for r in d["rows"].values()]
        if not items:
            continue
        n = Counter(len(v) for v in items).most_common(1)[0][0]
        items = [v for v in items if len(v) == n]
        cats = sorted({x for v in items for x in v})
        table = [[v.count(c) for c in cats] for v in items]
        kappa, Pbar, Pe = fleiss_kappa(table)
        out[fld] = {"items": len(items), "raters": n, "kappa": kappa, "observed": Pbar, "chance": Pe}
    return out


def write_disagreements(data, path):
    rows = []
    for sid, d in data.items():
        for g, r in d["rows"].items():
            for fld in FIELDS:
                v = r["values"][fld]
                if len(set(v)) > 1:
                    rows.append({"scenario_id": sid, "gid": g, "field": fld,
                                 "values": " | ".join(f"{a}={x}" for a, x in zip(r["annotators"], v)),
                                 "adjudicated_value": ""})
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["scenario_id", "gid", "field", "values", "adjudicated_value"])
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def merge(data, root=None):
    p = paths(root)
    adj = {}
    af = os.path.join(p["root"], "adjudication.csv")
    if os.path.exists(af):
        with open(af, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                if r["adjudicated_value"].strip():
                    adj[(r["scenario_id"], r["gid"], r["field"])] = r["adjudicated_value"].strip()
    written, unresolved = 0, []
    for sid, d in data.items():
        s = d["scenario"]
        gold, missing = [], []
        for it in s["items"]:
            r = d["rows"].get(it["gid"])
            if r is None:
                missing.append((it["gid"], "labels"))
                continue
            final = {}
            for fld in FIELDS:
                v = r["values"][fld]
                final[fld] = v[0] if len(set(v)) == 1 else adj.get((sid, it["gid"], fld))
                if final[fld] is None:
                    missing.append((it["gid"], fld))
            g = {"gid": it["gid"], "type": final["type"], "status": final["status"],
                 "anchor_ids": it["anchor_ids"], "note": it["description"]}
            if final["target"] and final["target"] != NO_TARGET:
                g["target"] = final["target"]
            gold.append(g)
        if missing:
            unresolved.append((sid, missing))
            continue
        msgs_out = []
        for m in s["messages"]:
            mo = {"id": m["id"], "user": m["user"], "text": m["text"]}
            if m.get("reply_to") is not None:
                mo["reply_to"] = m["reply_to"]
            msgs_out.append(mo)
        out_obj = {"scenario_id": sid, "description": s.get("topic", ""), "creator": s["creator"],
                   "participants": s["participants"],
                   "messages": msgs_out,
                   "gold_items": gold,
                   "must_not_be_confirmed_ids": sorted({h["message_id"] for h in s.get("hedges") or []})}
        if s.get("hedges"):
            out_obj["hedges"] = s["hedges"]
        save(out_obj, os.path.join(p["gold"], sid + ".json"))
        written += 1
    return written, unresolved


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--merge", action="store_true")
    a = ap.parse_args()
    p = paths(a.root)
    data = collect(a.root)
    print(f"교차 표시가 2개 이상인 시나리오: {len(data)}개")
    for fld, r in kappa_report(data).items():
        k = "계산 불가(모두 같은 값)" if r["kappa"] is None else f"{r['kappa']:.3f}"
        print(f"{fld:7} 카파 {k}  관측 일치 {r['observed']:.3f}  우연 일치 {r['chance']:.3f}  (항목 {r['items']}개, 표시자 {r['raters']}명)")
    n = write_disagreements(data, os.path.join(p["root"], "disagreements.csv"))
    print(f"불일치 {n}칸 -> {os.path.join(p['root'], 'disagreements.csv')}")
    if a.merge:
        written, unresolved = merge(data, a.root)
        print(f"정답 확정 {written}개 -> {p['gold']}")
        for sid, miss in unresolved:
            print(f"  미확정 {sid}: {miss}")


if __name__ == "__main__":
    main()
