"""평가 데이터 공통 정의 - 파일 위치, 라벨 값, 읽기·쓰기 함수"""
import json
import os

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "eval_data"))

MEMBERS = ["한형빈", "김기범", "정서현"]
TYPES = ["question", "task", "decision"]
STATUSES = ["확정", "보류", "미결", "확인 필요"]
LANGS = ["ko", "ja", "en", "zh"]
NO_TARGET = "(없음)"


def paths(root=None):
    r = root or ROOT
    return {"root": r, "scen": os.path.join(r, "scenarios"), "labels": os.path.join(r, "labels"),
            "gold": os.path.join(r, "gold")}


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save(obj, path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")


def scenario_ids(root=None):
    d = paths(root)["scen"]
    if not os.path.isdir(d):
        return []
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json") and not f.startswith("_"))


def label_files(sid, root=None):
    d = paths(root)["labels"]
    if not os.path.isdir(d):
        return []
    return sorted(os.path.join(d, f) for f in os.listdir(d) if f.startswith(sid + ".") and f.endswith(".json"))
