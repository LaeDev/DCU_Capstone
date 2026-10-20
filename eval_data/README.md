# 평가 데이터 (한·일·영 혼합 시나리오 100개)

## 절차
1. **배정 확인**: `assignments.csv` — 작성자 33·33·34개, 각 시나리오의 정답 표시자는 작성자가 아닌 2명.
2. **작성** (작성자): `scenarios/S###.json`을 `scenarios/_template.json` 형식으로 만든다.
   - 메시지 20~40개, 참여자 언어 2개 이상, 한 문장 안의 언어 혼용·흐리는 표현(検討します, 다음에 밥 한번, let's circle back 등)을 섞는다.
   - `items`에는 카드에 들어가야 할 항목(질문·할 일·결정)의 근거 메시지 id와 설명만 적는다. **상태·종류·대상은 적지 않는다**(표시자가 단다).
   - 흐리는 표현은 `hedges`에 메시지 id와 함께 적는다(흐리는 표현 실험과 '확정 금지' 검사에 쓰임).
3. **교차 정답 표시** (표시자 2명, 서로 보지 않고): `labels/S###.<이름>.json`을 `labels/_template.S001.김기범.json` 형식으로 만든다.
4. **형식 검사**: `python eval_tools/validate.py` — 오류 0건이어야 다음 단계로.
5. **일치도**: `python eval_tools/agreement.py` — 종류·상태·대상별 플라이스 카파와 `disagreements.csv`.
6. **조정**: `disagreements.csv`를 `adjudication.csv`로 복사해 팀 합의로 `adjudicated_value`를 채운다.
7. **정답 확정**: `python eval_tools/agreement.py --merge` → `gold/S###.json` (poc2 평가기와 같은 형식).
8. **분리·봉인**: 시나리오 100개가 다 모이면 `python eval_tools/split.py --make`(개발 70/평가 30, 작성자별 같은 비율), 정답 확정 후 `python eval_tools/split.py --seal-gold`.
9. 개발 중에는 `split.py`의 `dev_ids()`만 사용. 평가용 30개는 최종 평가(14·15주)에 한 번만 `test_ids()`로 연다. `python eval_tools/split.py --verify`로 봉인이 유지되는지 확인한다.

카파 해석: 1 완전 일치, 0 우연 수준, 0.6 이상이면 상당한 일치. 보고서에는 카파와 함께 관측 일치율·우연 일치율을 같이 적는다.

## 라벨 기준
**종류(type)**
- `question`: 특정 사람에게 한 질문·요청
- `task`: 누군가 하기로 했거나 요청받은 일
- `decision`: 여럿이 정해야 하는 사안(날짜, 방법, 선택)

**상태(status)**
- `확정`: 2명 이상의 명시적 동의, 투표 종료, 담당자의 명시적 수락
- `보류`: '나중에', '월요일에 다시' 같은 명시적 연기
- `미결`: 합의 신호 없음, 동률·진행 중, 답 없는 질문, 한 명만 가볍게 호응
- `확인 필요`: 흐리는 표현으로만 답했고 후속 확인이 없음(거절일 수도 있음)

**대상(target)**: 질문을 받은 사람 또는 일을 맡은 사람의 참여자 이름. 없으면 `(없음)`.

## 파일
| 파일 | 내용 |
|---|---|
| `assignments.csv` | 작성자·표시자 배정 |
| `scenarios/S###.json` | 시나리오(작성자) |
| `labels/S###.<이름>.json` | 교차 정답 표시 |
| `disagreements.csv` / `adjudication.csv` | 불일치 칸 / 조정 결과 |
| `gold/S###.json` | 확정 정답 |
| `split.json` | 개발·평가 분리와 평가용 해시 |

도구 자체 검사: `python -m unittest eval_tools/test_eval_tools.py -v`
