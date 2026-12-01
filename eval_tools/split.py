"""개발용 70% / 평가용 30% 분리와 봉인 확인 (120개면 84 / 36).

작성자별로 같은 비율(약 23·23·24 / 10·10·10)이 되도록 seed 고정으로 나눈다.
평가용 시나리오(와 나중에 확정된 정답)의 SHA-256을 기록해, 개발 중에 바뀌지 않았는지 확인한다.

  python eval_tools/split.py --make        -> eval_data/split.json (+ 평가용 시나리오 해시)
  python eval_tools/split.py --seal-gold   -> 평가용 정답 파일 해시 추가 (정답 확정 후 1회)
  python eval_tools/split.py --verify      -> 해시가 그대로인지 확인, 바뀌었으면 종료 코드 1

개발 코드에서는 dev_ids()만 쓰고, 평가용은 최종 평가(14·15주) 때 test_ids()로 한 번만 쓴다.
"""
import argparse
import hashlib
import os
import random
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval_tools.common import load, paths, save, scenario_ids  # noqa: E402

SEED = 20261020


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def make(root=None, test_ratio=0.3):
    p = paths(root)
    by = {}
    for sid in scenario_ids(root):
        by.setdefault(load(os.path.join(p["scen"], sid + ".json"))["creator"], []).append(sid)
    rng = random.Random(SEED)
    dev, test = [], []
    for creator in sorted(by):
        ids = sorted(by[creator])
        rng.shuffle(ids)
        k = round(len(ids) * test_ratio)
        test += ids[:k]
        dev += ids[k:]
    split = {"seed": SEED, "dev": sorted(dev), "test": sorted(test),
             "test_scenario_sha256": {s: sha(os.path.join(p["scen"], s + ".json")) for s in sorted(test)},
             "test_gold_sha256": {}}
    save(split, os.path.join(p["root"], "split.json"))
    return split


def seal_gold(root=None):
    p = paths(root)
    sp = load(os.path.join(p["root"], "split.json"))
    for s in sp["test"]:
        g = os.path.join(p["gold"], s + ".json")
        if not os.path.exists(g):
            raise SystemExit(f"평가용 정답 {s}가 아직 확정되지 않음")
        sp["test_gold_sha256"][s] = sha(g)
    save(sp, os.path.join(p["root"], "split.json"))
    return sp


def verify(root=None):
    p = paths(root)
    sp = load(os.path.join(p["root"], "split.json"))
    bad = []
    for s, h in sp["test_scenario_sha256"].items():
        f = os.path.join(p["scen"], s + ".json")
        if not os.path.exists(f) or sha(f) != h:
            bad.append(f"scenarios/{s}.json")
    for s, h in sp.get("test_gold_sha256", {}).items():
        f = os.path.join(p["gold"], s + ".json")
        if not os.path.exists(f) or sha(f) != h:
            bad.append(f"gold/{s}.json")
    return bad


def dev_ids(root=None):
    return load(os.path.join(paths(root)["root"], "split.json"))["dev"]


def test_ids(root=None):
    bad = verify(root)
    if bad:
        raise SystemExit(f"평가용 데이터가 봉인 후 바뀜: {bad}")
    return load(os.path.join(paths(root)["root"], "split.json"))["test"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--make", action="store_true")
    g.add_argument("--seal-gold", action="store_true")
    g.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    if a.make:
        sp = make(a.root)
        print(f"개발용 {len(sp['dev'])}개, 평가용 {len(sp['test'])}개 -> split.json")
    elif a.seal_gold:
        sp = seal_gold(a.root)
        print(f"평가용 정답 {len(sp['test_gold_sha256'])}개 해시 기록")
    else:
        bad = verify(a.root)
        print("봉인 유지됨" if not bad else f"바뀐 파일: {bad}")
        sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
