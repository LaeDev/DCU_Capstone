import csv
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from core.extractor import evaluate
from eval_tools import agreement, assign, split, validate
from eval_tools.common import MEMBERS, load, paths, save

REPO = str(Path(__file__).resolve().parent.parent)


class FleissKappa(unittest.TestCase):
    def test_wikipedia_example(self):
        # Wikipedia Fleiss' kappa 예시(10항목, 14명, 5범주): k=0.210, Pbar=0.378, Pe=0.213
        t = [[0, 0, 0, 0, 14], [0, 2, 6, 4, 2], [0, 0, 3, 5, 6], [0, 3, 9, 2, 0], [2, 2, 8, 1, 1],
             [7, 7, 0, 0, 0], [3, 2, 6, 3, 0], [2, 5, 3, 2, 2], [6, 5, 2, 1, 0], [0, 2, 2, 3, 7]]
        k, Pbar, Pe = agreement.fleiss_kappa(t)
        self.assertAlmostEqual(k, 0.210, places=3)
        self.assertAlmostEqual(Pbar, 0.378, places=3)
        self.assertAlmostEqual(Pe, 0.213, places=3)

    def test_perfect_and_undefined(self):
        self.assertAlmostEqual(agreement.fleiss_kappa([[2, 0], [0, 2], [2, 0]])[0], 1.0)
        # 전원 동일 범주면 분모가 0이라 None 반환
        self.assertIsNone(agreement.fleiss_kappa([[2, 0], [2, 0]])[0])

    def test_rejects_uneven_raters(self):
        with self.assertRaises(ValueError):
            agreement.fleiss_kappa([[2, 0], [1, 0]])


class Assignments(unittest.TestCase):
    def test_counts_and_no_self_labeling(self):
        rows = assign.assignments(100)
        self.assertEqual(len(rows), 100)
        counts = [sum(r["creator"] == m for r in rows) for m in MEMBERS]
        self.assertEqual(counts, [33, 33, 34])
        for r in rows:
            self.assertNotIn(r["creator"], (r["annotator_1"], r["annotator_2"]))
            self.assertNotEqual(r["annotator_1"], r["annotator_2"])


def to_scenario(conv, sid, creator):
    return {"scenario_id": sid, "creator": creator, "topic": conv["description"],
            "participants": conv["participants"], "messages": conv["messages"],
            "items": [{"gid": g["gid"], "anchor_ids": g["anchor_ids"], "description": g["note"]} for g in conv["gold_items"]],
            "hedges": [{"message_id": i, "expression": ""} for i in conv["must_not_be_confirmed_ids"]]}


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="evaltest_")
        self.convs = [load(os.path.join(REPO, "data", f)) for f in ("sample_conversation.json", "heldout_conversation.json")]
        rows = assign.assignments(9)
        for i, r in enumerate(rows):
            conv = self.convs[i % 2]
            save(to_scenario(conv, r["scenario_id"], r["creator"]), os.path.join(paths(self.root)["scen"], r["scenario_id"] + ".json"))
            for j, who in enumerate((r["annotator_1"], r["annotator_2"])):
                labels = {g["gid"]: {"type": g["type"], "status": g["status"], "target": g.get("target")} for g in conv["gold_items"]}
                # 불일치 케이스를 만들려고 두 번째 표시자만 첫 항목 상태를 바꾼다.
                if j == 1:
                    first = conv["gold_items"][0]["gid"]
                    labels[first]["status"] = "미결" if labels[first]["status"] != "미결" else "보류"
                save({"scenario_id": r["scenario_id"], "annotator": who, "labels": labels},
                     os.path.join(paths(self.root)["labels"], f"{r['scenario_id']}.{who}.json"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_validate_kappa_merge_split(self):
        p = paths(self.root)
        for sid in sorted(os.listdir(p["scen"])):
            s = load(os.path.join(p["scen"], sid))
            err, warn, gids, parts = validate.check_scenario(sid[:-5], s)
            self.assertEqual(err, [], err)
        data = agreement.collect(self.root)
        self.assertEqual(len(data), 9)
        rep = agreement.kappa_report(data)
        self.assertAlmostEqual(rep["type"]["kappa"], 1.0)
        self.assertLess(rep["status"]["kappa"], 1.0)
        self.assertEqual(rep["status"]["items"], 81)
        n = agreement.write_disagreements(data, os.path.join(self.root, "disagreements.csv"))
        self.assertEqual(n, 9)
        written, unresolved = agreement.merge(data, self.root)
        self.assertEqual(written, 0)
        self.assertEqual(len(unresolved), 9)
        with open(os.path.join(self.root, "disagreements.csv"), encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
        # 조정안으로 첫 번째 표시자 값을 채택한다.
        for r in rows:
            r["adjudicated_value"] = r["values"].split(" | ")[0].split("=", 1)[1]
        with open(os.path.join(self.root, "adjudication.csv"), "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
        written, unresolved = agreement.merge(data, self.root)
        self.assertEqual((written, unresolved), (9, []))
        g = load(os.path.join(p["gold"], "S001.json"))
        src = self.convs[0]
        self.assertEqual([x["status"] for x in g["gold_items"]], [x["status"] for x in src["gold_items"]])
        self.assertEqual(g["must_not_be_confirmed_ids"], sorted(src["must_not_be_confirmed_ids"]))
        self.assertEqual([h["message_id"] for h in g["hedges"]], src["must_not_be_confirmed_ids"])
        self.assertEqual(evaluate([], g)["recall"], 0.0)
        sp = split.make(self.root)
        self.assertEqual((len(sp["dev"]), len(sp["test"])), (6, 3))
        creators = {load(os.path.join(p["scen"], s + ".json"))["creator"] for s in sp["test"]}
        self.assertEqual(len(creators), 3)
        self.assertEqual(split.make(self.root)["test"], sp["test"])
        split.seal_gold(self.root)
        self.assertEqual(split.verify(self.root), [])
        t = os.path.join(p["gold"], sp["test"][0] + ".json")
        with open(t, "a", encoding="utf-8") as f:
            f.write(" ")
        self.assertEqual(split.verify(self.root), [f"gold/{sp['test'][0]}.json"])


if __name__ == "__main__":
    unittest.main()
