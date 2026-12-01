"""시나리오 120개의 작성자(40/40/40)와 교차 정답 표시자(작성자가 아닌 2명)를 배정한다.

실행: python eval_tools/assign.py            -> eval_data/assignments.csv
"""
import argparse
import csv
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval_tools.common import MEMBERS, paths  # noqa: E402


def assignments(n=120, members=MEMBERS):
    base, extra = divmod(n, len(members))
    counts = [base + (1 if i >= len(members) - extra else 0) for i in range(len(members))]  # 33, 33, 34
    rows, k = [], 1
    for creator, c in zip(members, counts):
        others = [m for m in members if m != creator]
        for _ in range(c):
            rows.append({"scenario_id": f"S{k:03d}", "creator": creator,
                         "annotator_1": others[0], "annotator_2": others[1]})
            k += 1
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--root", default=None)
    a = ap.parse_args()
    rows = assignments(a.n)
    out = os.path.join(paths(a.root)["root"], "assignments.csv")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    by = {}
    for r in rows:
        by[r["creator"]] = by.get(r["creator"], 0) + 1
    print(out, by)


if __name__ == "__main__":
    main()
