"""개발(70%) / 평가(30%) 분리와 평가용 파일 SHA-256 봉인 관리.
실행: `python -X utf8 -m eval_tools.split --make | --seal-gold | --verify`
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
