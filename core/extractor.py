"""LLM 구조화 추출, 프롬프트, Ollama 클라이언트, 주제 분할, 다수결 병합 및 평가 채점기."""
from __future__ import annotations

import os
import time
from collections import Counter
from typing import Any, Literal, Sequence

import requests
from pydantic import BaseModel, Field, ValidationError

STATUS: list[str] = ["확정", "보류", "미결", "확인 필요"]
StatusLiteral = Literal["확정", "보류", "미결", "확인 필요"]
ItemTypeLiteral = Literal["question", "task", "decision"]


class Item(BaseModel):
    """대화에서 추출한 단일 카드 항목(질문, 할 일, 결정)."""

    type: ItemTypeLiteral
    summary: str
    status: StatusLiteral
    owner: str | None = None
    target_users: list[str] = Field(default_factory=list)
    evidence_ids: list[int] = Field(default_factory=list)
    confidence: float = 0.0


class Result(BaseModel):
    items: list[Item]


class Item3(BaseModel):
    """v3 구조화 출력 스키마: 근거 ID 1~8개 및 사람 필드를 필수 키로 강제한다."""

    type: ItemTypeLiteral
    summary: str
    status: StatusLiteral
    owner: str | None
    target_users: list[str]
    evidence_ids: list[int] = Field(min_length=1, max_length=8)
    confidence: float


class Result3(BaseModel):
    items: list[Item3]


class Topic(BaseModel):
    label: str
    message_ids: list[int] = Field(min_length=1, max_length=40)


class Segmentation(BaseModel):
    topics: list[Topic] = Field(min_length=1, max_length=15)


SYSTEM_V1 = """너는 다국어(한국어·일본어·영어) 그룹 채팅에서 '질문 / 할 일 / 결정' 항목을 뽑는 추출기다.
요약문을 쓰지 말고, 반드시 주어진 JSON 스키마만 채워라.

상태(status) 판정 기준 — 반드시 지켜라:
- 확정: 2명 이상의 명시적 동의, 투표 종료, 담당자의 명시적 수락이 있을 때만. evidence_ids에 그 근거 메시지 ID를 모두 넣는다.
- 보류: '다음에/월요일에 다시' 같은 명시적 연기 표현이 있을 때.
- 미결: 질문·제안 후 합의 신호가 없거나, 투표가 동률·진행 중일 때. 답이 없는 질문도 미결.
- 확인 필요: 완곡·간접 표현(예: 検討します, '다음에 밥 한번', 'we'll see')만 있고 후속 확인이 없을 때. 뜻을 추측해서 확정하지 마라.
애매하면 더 보수적인 라벨(확정 → 미결/확인 필요)을 고른다.
인사·잡담(밥 한번 먹자 같은 인사치레 포함)은 결정이나 할 일로 만들지 않는다.
question 항목은 target_users에 질문을 받은 사람을, task 항목은 owner에 담당자를 넣는다.
summary는 한국어 한 문장."""

SYSTEM_V2 = """너는 다국어(한국어·일본어·영어) 그룹 채팅에서 '질문 / 할 일 / 결정' 항목을 뽑는 추출기다.
요약문을 쓰지 말고, 반드시 주어진 JSON 스키마만 채워라. summary는 한국어 한 문장.

[항목 종류]
- question: 특정 사람에게 한 질문이나 요청. 답이 달리지 않았으면 status는 '미결'.
- task: 누군가 하기로 했거나 해 달라고 요청받은 일.
- decision: 여럿이 함께 정해야 하는 사안(날짜, 방법, 선택 등).
결정 사항을 '~했는가?' 같은 질문 형태로 바꿔 쓰지 마라. 결정은 decision으로 쓴다.

[사람 필드]
- question 항목: target_users에 질문·요청을 받은 사람 이름을 넣는다.
- task 항목: owner에 담당자 이름을 넣는다.
- 이름은 참여자 목록의 표기 그대로 쓴다. 'さん', '님' 같은 호칭은 붙이지 않는다. 대상이 불분명하면 비워 둔다.

[상태 판정] - 반드시 지켜라
- 확정: 2명 이상의 명시적 동의, 투표 종료, 담당자의 명시적 수락이 있을 때만. 근거 메시지 ID를 evidence_ids에 모두 넣는다. 한 사람의 의견이나 사실 보고만으로는 확정이 아니다.
- 보류: '나중에', '다음에', '월요일에 다시' 같은 명시적 연기 표현이 있을 때.
- 미결: 제안·질문 후 합의 신호가 없거나, 투표가 동률·진행 중일 때. 한 명만 호응했거나 '아마', 'probably', 'sounds good' 같은 불확실하거나 가벼운 반응만 있으면 확정이 아니라 미결. 답이 없는 질문도 미결.
- 확인 필요: 요청이나 제안에 완곡·간접 표현(検討します, 善処します, 'we'll see', '다음에 밥 한번')으로만 답했고 후속 확인이 없을 때. 이런 표현은 거절일 수도 있으니 뜻을 추측해서 확정하지 마라.
애매하면 더 보수적인 라벨(확정 -> 미결/확인 필요)을 고른다.

[빠뜨리지 않기]
- 대화에 서로 다른 주제가 여러 개면 주제마다 항목을 따로 만든다. 한 항목에 여러 주제를 섞지 마라.
- 답이 없는 질문·요청도 반드시 항목으로 넣는다.
- 인사·잡담(밥 한번 먹자 같은 인사치레 포함)은 항목으로 만들지 않는다."""

SYSTEM_V3 = SYSTEM_V2 + """

[필수 필드] - 스키마가 강제한다
- 모든 항목의 evidence_ids에는 그 항목의 근거가 된 메시지 ID를 1개 이상 반드시 넣는다.
- task 항목은 owner를, question 항목은 target_users를 대화에서 알 수 있으면 반드시 채운다."""

SEG_SYSTEM = """너는 다국어(한국어·일본어·영어) 그룹 채팅을 주제별로 나누는 도구다. 반드시 주어진 JSON 스키마만 채워라.
- 모든 메시지 ID를 정확히 한 주제에 넣는다. 빠뜨리거나 두 주제에 중복해 넣지 마라.
- 같은 사안(같은 일정, 같은 결정, 같은 질문과 그 답)에 관한 메시지는 떨어져 있어도 한 주제로 묶는다.
- 서로 다른 사안은 다른 주제로 나눈다.
- 인사·잡담은 label을 '잡담'으로 한 주제에 모은다.
- label은 한국어 짧은 명사구."""

THINK_BRIEF = "\n사고(thinking)는 핵심 판단만 간결하게(영어로 5~8줄 이내) 정리하고 바로 JSON을 출력하라."

# Ollama 런타임 설정
_NO_THINK_MODELS: set[str] = set()
THINK: bool = False
KEEP_ALIVE: str = os.environ.get("OLLAMA_KEEP_ALIVE", "2h")
TIMEOUT: int = int(os.environ.get("OLLAMA_TIMEOUT", "180"))

CONSERVATIVE: list[str] = ["확인 필요", "미결", "보류", "확정"]


def build_prompt(conv: dict[str, Any]) -> str:
    """대화 dict(participants, messages)를 LLM 입력용 사용자 프롬프트로 직렬화한다."""
    lines = [f"[{m['id']}] {m['user']}: {m['text']}" for m in conv["messages"]]
    return "참여자: " + ", ".join(conv["participants"]) + "\n\n대화:\n" + "\n".join(lines)


def unload_model(model: str, host: str) -> None:
    """모델 전환 시 이전 모델을 VRAM에서 내려 메모리 경합을 막는다(실패해도 무시)."""
    try:
        requests.post(f"{host}/api/generate", json={"model": model, "keep_alive": 0}, timeout=15)
    except requests.exceptions.RequestException:
        pass


def call_ollama(
    model: str,
    system: str,
    user: str,
    host: str,
    seed: int,
    schema: type[BaseModel] | None = None,
    temperature: float = 0,
) -> tuple[str, float, dict[str, Any]]:
    """Ollama /api/chat 구조화 출력 호출(think 미지원 모델 자동 폴백, 최대 3회 재시도)."""
    num_predict = 4096 if THINK else 2048
    sys_msg = (system + THINK_BRIEF) if (THINK and model not in _NO_THINK_MODELS) else system
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user},
        ],
        "format": (schema or Result).model_json_schema(),
        "stream": False,
        "keep_alive": KEEP_ALIVE,
        "options": {
            "temperature": temperature,
            "seed": seed,
            "num_ctx": 8192,
            "num_predict": num_predict,
        },
    }
    if model not in _NO_THINK_MODELS:
        body["think"] = THINK
    t0 = time.time()
    resp = None
    for attempt in (1, 2, 3):
        try:
            resp = requests.post(f"{host}/api/chat", json=body, timeout=TIMEOUT)
            if (
                resp.status_code == 400
                and "think" in body
                and "think" in (getattr(resp, "text", "") or "").lower()
            ):
                _NO_THINK_MODELS.add(model)
                body.pop("think", None)
                resp = requests.post(f"{host}/api/chat", json=body, timeout=TIMEOUT)
            resp.raise_for_status()
            break
        except requests.exceptions.RequestException as exc:
            print(f"ollama error (attempt {attempt}): {exc}", flush=True)
            if attempt == 3:
                raise
            time.sleep(3)
    assert resp is not None
    data = resp.json()
    meta = {k: data.get(k) for k in ("eval_count", "prompt_eval_count")}
    return data["message"]["content"], time.time() - t0, meta


def segment(
    conv: dict[str, Any],
    args: Any,
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """대화를 주제별 메시지 ID 묶음으로 분할한다(미배정 메시지는 '(미배정)' 주제로 보존)."""
    user = build_prompt(conv)
    raw, sec, _ = call_ollama(
        args.model,
        SEG_SYSTEM,
        user,
        args.host,
        seed,
        Segmentation,
        args.temperature,
    )
    ids = [m["id"] for m in conv["messages"]]
    topics: list[dict[str, Any]] = []
    seen: set[int] = set()
    err: str | None = None
    try:
        seg = Segmentation.model_validate_json(raw)
        for topic in seg.topics:
            mids = [i for i in topic.message_ids if i in ids and i not in seen]
            seen.update(mids)
            if mids:
                topics.append({"label": topic.label, "message_ids": sorted(mids)})
    except ValidationError as exc:
        err = str(exc)[:300]
    missing = [i for i in ids if i not in seen]
    if missing:
        topics.append({"label": "(미배정)", "message_ids": missing})
    record = {
        "user_prompt": user,
        "raw_response": raw,
        "seconds": round(sec, 1),
        "schema_error": err,
        "unassigned_ids": missing,
    }
    return topics, record


def majority(values: Sequence[Any], tie_order: Sequence[Any] | None = None) -> Any:
    """최빈값을 반환하되, 동률이면 tie_order에서 앞선(보수적인) 값을 고른다."""
    counts = Counter(values)
    top = max(counts.values())
    tied = [v for v in counts if counts[v] == top]
    if len(tied) == 1 or not tie_order:
        return tied[0]
    return min(tied, key=lambda v: tie_order.index(v) if v in tie_order else 99)


def vote(runs: Sequence[Sequence[Item]], min_votes: int) -> list[Item]:
    """여러 seed 실행 결과를 근거 ID 자카드(>=0.3)로 군집화해 min_votes 이상 항목만 다수결 병합한다."""
    clusters: list[list[tuple[int, Item]]] = []
    for run_idx, items in enumerate(runs):
        for item in items:
            best_cluster = None
            best_jaccard = 0.0
            item_ev = set(item.evidence_ids)
            for cluster in clusters:
                if any(r == run_idx for r, _ in cluster):
                    continue
                cluster_ev = set().union(*[set(x.evidence_ids) for _, x in cluster])
                jaccard = len(cluster_ev & item_ev) / max(1, len(cluster_ev | item_ev))
                if jaccard > best_jaccard:
                    best_cluster, best_jaccard = cluster, jaccard
            if best_cluster is not None and best_jaccard >= 0.3:
                best_cluster.append((run_idx, item))
            else:
                clusters.append([(run_idx, item)])

    merged: list[Item] = []
    for cluster in clusters:
        if len(cluster) < min_votes:
            continue
        its = [x for _, x in cluster]
        need = (len(its) + 1) // 2
        ev_counts = Counter(e for x in its for e in set(x.evidence_ids))
        ev = sorted(e for e, k in ev_counts.items() if k >= need) or sorted(its[0].evidence_ids)
        owners = [x.owner for x in its if x.owner]
        targets = [tuple(sorted(x.target_users)) for x in its if x.target_users]
        merged.append(
            Item(
                type=majority([x.type for x in its]),
                summary=its[0].summary,
                status=majority([x.status for x in its], CONSERVATIVE),
                owner=majority(owners) if owners else None,
                target_users=list(majority(targets)) if targets else [],
                evidence_ids=ev,
                confidence=len(cluster) / len(runs),
            )
        )
    return merged


def evaluate(items: Sequence[Item], conv: dict[str, Any]) -> dict[str, Any]:
    """추출 항목 목록을 정답(gold_items)과 근거 ID 겹침으로 1:1 매칭해 지표를 계산한다."""
    gold = conv["gold_items"]
    pairs: list[tuple[int, int, int]] = []
    for gi, g in enumerate(gold):
        anchors = set(g["anchor_ids"])
        for ii, it in enumerate(items):
            overlap = len(set(it.evidence_ids) & anchors)
            if overlap:
                pairs.append((overlap, gi, ii))
    pairs.sort(key=lambda x: (-x[0], x[1], x[2]))

    gmap: dict[int, int] = {}
    used: set[int] = set()
    for _, gi, ii in pairs:
        if gi in gmap or ii in used:
            continue
        gmap[gi] = ii
        used.add(ii)

    rows: list[dict[str, Any]] = []
    rec = st = ty = pe = pe_n = crit = 0
    for gi, g in enumerate(gold):
        it = items[gmap[gi]] if gi in gmap else None
        rec += bool(it)
        st += bool(it and it.status == g["status"])
        ty += bool(it and it.type == g["type"])
        person_ok: bool | None = None
        if "target" in g:
            pe_n += 1
            names = [
                x.lower()
                for x in ([it.owner] if it and it.owner else [])
                + (it.target_users if it else [])
            ]
            person_ok = g["target"].lower() in names
            pe += int(person_ok)
        if it and it.status == "확정" and g["status"] != "확정":
            crit += 1
        rows.append(
            {
                "gid": g["gid"],
                "gold_type": g["type"],
                "gold_status": g["status"],
                "gold_target": g.get("target"),
                "pred_type": it.type if it else None,
                "pred_status": it.status if it else "(놓침)",
                "pred_owner": it.owner if it else None,
                "pred_targets": it.target_users if it else None,
                "pred_evidence": it.evidence_ids if it else None,
                "status_ok": bool(it and it.status == g["status"]),
                "person_ok": person_ok,
                "note": g["note"],
            }
        )

    bad_ids = set(conv.get("must_not_be_confirmed_ids", []))
    hedge_confirmed = sum(
        1 for it in items if it.status == "확정" and (set(it.evidence_ids) & bad_ids)
    )
    n_gold = len(gold)
    tq = [it for it in items if it.type in ("task", "question")]
    filled = sum(1 for it in tq if (it.owner if it.type == "task" else it.target_users))
    return {
        "gold_n": n_gold,
        "recall": rec / n_gold,
        "status_acc": st / n_gold,
        "type_acc": ty / n_gold,
        "no_evidence_items": sum(1 for it in items if not it.evidence_ids),
        "person_filled": f"{filled}/{len(tq)}",
        "person_ok": pe,
        "person_n": pe_n,
        "critical_mislabel": crit,
        "hedge_confirmed": hedge_confirmed,
        "items": len(items),
        "spurious_items": len(items) - len(used),
        "rows": rows,
    }
