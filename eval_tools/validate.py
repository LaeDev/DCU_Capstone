"""시나리오와 라벨 파일 형식 검증. 오류가 있으면 종료 코드 1.
실행: `python -X utf8 -m eval_tools.validate [--root eval_data]`
"""
import argparse
import csv
import os
import sys

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval_tools.common import LANGS, MEMBERS, NO_TARGET, STATUSES, TYPES, label_files, load, paths, scenario_ids  # noqa: E402


def check_scenario(sid, s):
    err, warn = [], []
    if s.get("scenario_id") != sid:
        err.append(f"scenario_id가 파일명({sid})과 다름: {s.get('scenario_id')}")
    if s.get("creator") not in MEMBERS:
        err.append(f"creator는 {MEMBERS} 중 하나여야 함: {s.get('creator')}")
    parts = s.get("participants") or {}
    if not parts:
        err.append("participants 없음")
    for name, lang in parts.items():
        if lang not in LANGS:
            err.append(f"참여자 {name}의 언어 {lang}는 {LANGS} 중 하나여야 함")
    if len(set(parts.values())) < 2:
        warn.append("참여자 언어가 1개뿐 (다국어 시나리오 아님)")
    ids, prev = set(), 0
    for m in s.get("messages") or []:
        mid = m.get("id")
        if not isinstance(mid, int) or mid in ids or mid <= prev:
            err.append(f"메시지 id는 겹치지 않는 증가 정수여야 함: {mid}")
        if m.get("user") not in parts:
            err.append(f"메시지 {mid}: 참여자 목록에 없는 user {m.get('user')}")
        if not str(m.get("text", "")).strip():
            err.append(f"메시지 {mid}: text 비어 있음")
        rt = m.get("reply_to")
        if rt is not None and rt not in ids:
            err.append(f"메시지 {mid}: reply_to {rt}는 앞선 메시지 id여야 함")
        for who in m.get("mentions") or []:
            if who not in parts:
                err.append(f"메시지 {mid}: 참여자가 아닌 멘션 {who}")
        ids.add(mid)
        prev = mid if isinstance(mid, int) else prev
    if len(ids) < 10:
        warn.append(f"메시지가 {len(ids)}개뿐")
    gids = set()
    for it in s.get("items") or []:
        g = it.get("gid")
        if not g or g in gids:
            err.append(f"items의 gid가 없거나 중복: {g}")
        gids.add(g)
        bad = [a for a in it.get("anchor_ids") or [] if a not in ids]
        if not it.get("anchor_ids") or bad:
            err.append(f"{g}: anchor_ids가 비었거나 없는 메시지 id 포함 {bad}")
        if not str(it.get("description", "")).strip():
            err.append(f"{g}: description 비어 있음")
        for k in ("status", "type", "target"):
            if k in it:
                warn.append(f"{g}: 작성자가 '{k}'를 적었음 - 정답은 교차 표시자가 따로 단다")
    if not gids:
        err.append("items 없음")
    for h in s.get("hedges") or []:
        if h.get("message_id") not in ids:
            err.append(f"hedges: 없는 메시지 id {h.get('message_id')}")
    return err, warn, gids, parts


def check_label(path, s, gids, parts, assigned):
    err, warn = [], []
    lab = load(path)
    who = lab.get("annotator")
    if who not in MEMBERS:
        err.append(f"annotator는 {MEMBERS} 중 하나여야 함: {who}")
    if who == s.get("creator"):
        err.append("작성자가 자기 시나리오에 정답을 표시함")
    if assigned and who not in assigned:
        warn.append(f"배정표에 없는 표시자 {who} (배정: {assigned})")
    labels = lab.get("labels") or {}
    missing = sorted(gids - set(labels))
    if missing:
        err.append(f"표시 안 한 항목 {missing}")
    for g, v in labels.items():
        if g not in gids:
            err.append(f"시나리오에 없는 항목 {g}")
            continue
        if v.get("type") not in TYPES:
            err.append(f"{g}: type은 {TYPES} 중 하나")
        if v.get("status") not in STATUSES:
            err.append(f"{g}: status는 {STATUSES} 중 하나")
        t = v.get("target") or NO_TARGET
        if t != NO_TARGET and t not in parts:
            err.append(f"{g}: target {t}는 참여자 이름 또는 '{NO_TARGET}'")
    return err, warn


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    a = ap.parse_args()
    p = paths(a.root)
    assigned = {}
    af = os.path.join(p["root"], "assignments.csv")
    if os.path.exists(af):
        with open(af, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                assigned[r["scenario_id"]] = [r["annotator_1"], r["annotator_2"]]
    n_err = 0
    sids = scenario_ids(a.root)
    for sid in sids:
        s = load(os.path.join(p["scen"], sid + ".json"))
        err, warn, gids, parts = check_scenario(sid, s)
        if assigned.get(sid) is not None and s.get("creator") in assigned[sid]:
            err.append("배정표상 표시자가 작성자로 되어 있음")
        for lf in label_files(sid, a.root):
            e2, w2 = check_label(lf, s, gids, parts, assigned.get(sid))
            err += [f"[{os.path.basename(lf)}] {x}" for x in e2]
            warn += [f"[{os.path.basename(lf)}] {x}" for x in w2]
        for x in err:
            print(f"오류 {sid}: {x}")
        for x in warn:
            print(f"주의 {sid}: {x}")
        n_err += len(err)
    print(f"시나리오 {len(sids)}개 검사, 오류 {n_err}건")
    sys.exit(1 if n_err else 0)


if __name__ == "__main__":
    main()
