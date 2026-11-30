"""eval_tools/run_topic_eval.py 자체 검사 (ARI·NMI 수학 검증 + 가짜 분할기).
실행: python -m unittest eval_tools/test_topic_eval.py -v
"""
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import run_topic_eval as TE  # noqa: E402
from common import save  # noqa: E402


class TopicEvalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="topictest_")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ari_and_nmi_known_values(self):
        g = ["A", "A", "B", "B", "C", "C"]
        # 완전 일치 (라벨 이름은 달라도 됨)
        self.assertAlmostEqual(TE.adjusted_rand_index(g, [1, 1, 2, 2, 3, 3]), 1.0, places=6)
        self.assertAlmostEqual(TE.normalized_mutual_information(g, [1, 1, 2, 2, 3, 3]), 1.0, places=6)
        # 단일 클러스터 붕괴 -> ARI = 0, NMI = 0
        self.assertAlmostEqual(TE.adjusted_rand_index(g, [0, 0, 0, 0, 0, 0]), 0.0, places=6)
        self.assertAlmostEqual(TE.normalized_mutual_information(g, [0, 0, 0, 0, 0, 0]), 0.0, places=6)
        # 표준 예시: [0,0,1,1] vs [0,0,1,2] -> ARI = 0.5714... (comb2(2)=1, a=2, b=1, total=6 -> (1 - 2/6) / (1.5 - 2/6) = (2/3)/(7/6) = 4/7)
        self.assertAlmostEqual(TE.adjusted_rand_index([0, 0, 1, 1], [0, 0, 1, 2]), 4 / 7, places=6)

    def test_collapse_detection_and_runner(self):
        conv = {
            "scenario_id": "S999",
            "participants": {"민수": "ko", "Alex": "en"},
            "messages": [{"id": i, "user": "민수", "text": f"m{i}"} for i in range(1, 9)],
            "gold_items": [
                {"gid": "G1", "type": "decision", "status": "확정", "anchor_ids": [1, 2], "note": "a"},
                {"gid": "G2", "type": "decision", "status": "미결", "anchor_ids": [3, 4], "note": "b"},
                {"gid": "G3", "type": "task", "status": "확정", "anchor_ids": [5, 6], "note": "c"},
                {"gid": "G4", "type": "question", "status": "미결", "anchor_ids": [7, 8], "note": "d"},
            ],
        }
        f = os.path.join(self.tmp, "S999.json")
        save(conv, f)

        def collapsed_seg(c, seed):
            return [{"label": "전체", "message_ids": [1, 2, 3, 4, 5, 6, 7, 8]}], {"seconds": 0.1, "unassigned_ids": []}

        out = os.path.join(self.tmp, "topic_run")
        summary, _ = TE.run_experiment([f], [1], 0.0, out, "files", seg_fn=collapsed_seg)
        self.assertEqual(summary["overall"]["ari"], 0.0)
        self.assertEqual(summary["overall"]["collapse_rate"], 1.0)
        self.assertTrue(os.path.exists(os.path.join(out, "summary.md")))


if __name__ == "__main__":
    unittest.main()
