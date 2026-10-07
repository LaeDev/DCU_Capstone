"""PoC ② — 합성 대화 1개 → Qwen3-8B(Ollama) JSON 추출 → 규칙 검사 → 정답 비교

실행:  python poc2_extract.py [sample_conversation.json] [--model qwen3:8b]
필요:  Ollama 실행 중 (ollama serve), `ollama pull qwen3:8b`,  pip install requests pydantic
"""
import argparse, json, sys, time
from typing import List, Literal, Optional

import requests
from pydantic import BaseModel, Field, ValidationError

STATUS = ["확정", "보류", "미결", "확인 필요"]


class Item(BaseModel):
    type: Literal["question", "task", "decision"]
    summary: str
    status: Literal["확정", "보류", "미결", "확인 필요"]
    owner: Optional[str] = None
    target_users: List[str] = Field(default_factory=list)
    evidence_ids: List[int] = Field(default_factory=list)
    confidence: float = 0.0


class Result(BaseModel):
    items: List[Item]


SYSTEM = """너는 다국어(한국어·일본어·영어) 그룹 채팅에서 '질문 / 할 일 / 결정' 항목을 뽑는 추출기다.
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


def build_prompt(conv):
    lines = [f"[{m['id']}] {m['user']}: {m['text']}" for m in conv["messages"]]
    return "참여자: " + ", ".join(conv["participants"]) + "\n\n대화:\n" + "\n".join(lines)


def call_ollama(model, conv, host):
    body = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": build_prompt(conv)}],
        "format": Result.model_json_schema(),  # 구조화 출력(JSON 스키마 강제)
        "stream": False,
        "think": False,  # Qwen3 사고 모드 끄기 (구버전 Ollama면 이 줄 삭제)
        "options": {"temperature": 0, "num_ctx": 8192},
    }
    t = time.time()
    r = requests.post(f"{host}/api/chat", json=body, timeout=600)
    r.raise_for_status()
    return r.json()["message"]["content"], time.time() - t


def apply_rules(items):
    """원칙 2: 근거 ID 없는 '확정'은 '확인 필요'로 강등"""
    demoted = 0
    for it in items:
        if it.status == "확정" and not it.evidence_ids:
            it.status = "확인 필요"
            demoted += 1
    return demoted


def evaluate(items, conv):
    gold = conv["gold_items"]
    matched, rows = 0, []
    critical = 0
    for g in gold:
        hit = next((it for it in items if set(it.evidence_ids) & set(g["anchor_ids"])), None)
        if hit:
            matched += 1
            if hit.status == "확정" and g["status"] != "확정":
                critical += 1
        rows.append((g["gid"], g["status"], hit.status if hit else "—(놓침)", g["note"]))
    bad_ids = set(conv.get("must_not_be_confirmed_ids", []))
    hedge_bad = [it for it in items if it.status == "확정" and set(it.evidence_ids) & bad_ids]
    n_check = sum(it.status == "확인 필요" for it in items)
    return {
        "recall": matched / len(gold),
        "critical_mislabel": critical,
        "indirect_confirmed": len(hedge_bad),
        "needs_check_ratio": (n_check / len(items)) if items else 0,
        "rows": rows,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="sample_conversation.json")
    ap.add_argument("--model", default="qwen3:8b")
    ap.add_argument("--host", default="http://localhost:11434")
    a = ap.parse_args()
    conv = json.load(open(a.path, encoding="utf-8"))

    raw, sec = call_ollama(a.model, conv, a.host)
    try:
        res = Result.model_validate_json(raw)
        schema_errors = 0
    except ValidationError as e:
        print("스키마 오류:", e)
        print(raw)
        sys.exit(1)

    demoted = apply_rules(res.items)
    ev = evaluate(res.items, conv)

    print(f"\n=== PoC ② 결과 · 모델 {a.model} · {len(conv['messages'])} 메시지 ===")
    print(f"처리 시간            : {sec:.1f}초")
    print(f"스키마 오류          : {schema_errors}")
    print(f"추출 항목 수         : {len(res.items)}  (규칙으로 강등: {demoted})")
    print(f"정답 Recall          : {ev['recall']:.2f}  ({round(ev['recall']*len(conv['gold_items']))}/{len(conv['gold_items'])})")
    print(f"치명적 오표시        : {ev['critical_mislabel']}  (확정 아닌 것을 '확정'으로)")
    print(f"간접 표현→확정       : {ev['indirect_confirmed']}  (検討します · 밥 한번)")
    print(f"'확인 필요' 비율     : {ev['needs_check_ratio']:.2f}")
    print("\n정답  | 정답 상태 | 예측 상태 | 내용")
    for r in ev["rows"]:
        print(f"{r[0]:5} | {r[1]:8} | {r[2]:9} | {r[3]}")
    print("\n--- 추출 결과(JSON) ---")
    print(json.dumps(res.model_dump(), ensure_ascii=False, indent=2))
    json.dump({"model": a.model, "seconds": sec, **{k: v for k, v in ev.items() if k != "rows"},
               "items": res.model_dump()["items"]}, open("poc2_result.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
