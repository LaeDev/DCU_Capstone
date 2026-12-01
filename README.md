# CORE (DCU Capstone)

다국어(한국어, 일본어, 영어, 중국어) LINE 그룹 채팅에서 **질문, 할 일, 결정**을 구조화해 추출하고, 참여자마다 자기 언어와 역할에 맞는 요약 카드를 제공하는 시스템입니다.

로컬 LLM(Ollama `qwen3:8b`)의 구조화 출력에 결정적 가드레일 규칙(R1~R13, R2c)과 미답 질문 규칙을 결합해, 「前向きに検討します」, `"I'll have to get back to you"`, `"생각해 볼게요"`, `"我考虑一下"` 같은 완곡하거나 모호한 표현이 **확정**으로 오표시되는 치명적 오류를 차단합니다.

## 핵심 기능 및 파이프라인

```mermaid
flowchart LR
    LINE["LINE 그룹 채팅<br/>(ko, ja, en, zh)"] -->|Webhook POST /callback| WH["core.webhook<br/>HMAC 서명 검증 및 중복 폐기"]
    WH --> DB["core.db_store<br/>SQLite WAL / PostgreSQL"]
    DB --> LC["core.live_card<br/>대화 창 선택 및 화자/언어 추정"]
    LC --> EXT["core.extractor<br/>Ollama 구조화 추출 (Result3)"]
    EXT --> RULES["core.rules<br/>결정적 가드레일 (R1~R13, R2c)"]
    RULES --> PERS["개인화 분류 및 미답 질문 복구<br/>(to_me, my_tasks, my_asks, open, decided, hold)"]
    PERS --> TR["이름 보호 및 상태 보존 번역<br/>(동일 언어 번역 캐시)"]
    TR --> UI["LIFF 라이브 카드 (/liff/)<br/>진행자 콘솔 및 부스 쇼케이스 (/demo/)"]
```

- **오확정 방지 가드레일 (`core/rules.py`)**: 근거 없는 확정 강등(R1), 발화자 2명 미만 확정 강등(R2), 호칭 및 한글 음차 정규화(R3), 질문 대상 미발화 차단(R2b), 결정 단독 호응 차단(R2c), 동률(R4), 불확실(R5), 완곡한 답(R6), 연기 표현(R7), 명시적 수락(R8), 잡담 및 추임새 제거(R9), 넓은 근거 축소(R10), 조건부(R11), 거절/불가(R12), 인용 답장 대상 복구(R13)를 적용합니다.
- **추출 후 번역 전략 (`core/live_card.py`)**: 원문 다국어 대화에서 먼저 1회 구조화 추출과 규칙 검사를 마친 뒤, 요약문만 참여자 언어로 번역합니다. 참여자 이름은 `<0>`, `<1>` 자리표시자로 보호하고, 비확정 항목이 완료 과거형으로 오역되지 않도록 상태 정보를 함께 전달합니다.
- **저장소 추상화 (`core/db_store.py`, `core/webhook.py`)**: 로컬 개발과 부스 시연에는 SQLite WAL을 사용하고, `DATABASE_URL=postgresql://...` 환경변수를 설정하면 `core/schema_postgres.sql` 스키마와 일치하는 PostgreSQL 백엔드로 전환합니다.
- **평가 하네스 및 교차 라벨링 (`eval_tools/`, `eval_data/`)**: 4개 언어 120개 평가 시나리오, 블라인드 교차 라벨링 웹 UI(`label_ui.py`), 플라이스 카파 계산(`agreement.py`), 개발/평가 세트 SHA-256 봉인(`split.py`), 다중 모델, 규칙 절제, 흐리는 표현, 번역 방식, 주제 분할(ARI/NMI) 비교 평가 도구를 포함합니다.

## 프로젝트 구조

```text
DCU_Capstone/
├── core/                      # 핵심 런타임 패키지
│   ├── db_store.py            # SQLite(WAL) / PostgreSQL 메시지 저장소 추상화
│   ├── schema_postgres.sql    # PostgreSQL 운영 스키마 DDL
│   ├── extractor.py           # Pydantic 스키마(Item, Result3), 프롬프트, Ollama 호출, 다수결, 채점기
│   ├── rules.py               # 결정적 후처리 규칙(R1~R13, R2c), 이름 정규화, 근거 축소, 중복 정리
│   ├── live_card.py           # 대화 창 선택, 언어 추정, 추출/개인화/번역 파이프라인 및 캐시
│   ├── webhook.py             # LINE 웹훅(/callback, /stats) - db_store 연동
│   └── server.py              # FastAPI 통합 서버(uvicorn core.server:app)
├── eval_tools/                # 평가 하네스, 블라인드 라벨링 UI, 절제/모델/번역/주제 평가 도구
├── eval_data/                 # 4개 언어 시나리오 120개(S001~S120), 배정표, 라벨 템플릿
├── data/                      # PoC 참조 대화(sample_conversation.json, heldout_conversation.json)
├── liff/                      # LINE LIFF 프론트엔드(live.html, card.html, webgpu.html, cards.json)
├── demo/                      # 진행자 콘솔 및 듀얼 모니터 부스 쇼케이스 웹 UI(stage.html, terminal.html 등)
├── scripts/                   # 운영 및 시연 보조 스크립트(demo_auto.py, start_showcase.ps1)
├── tests/                     # 단위 및 통합 테스트 스위트(54개 테스트)
├── docs/
│   ├── DEMO.md                # LINE/LIFF 라이브 시연 및 부스 쇼케이스 실행 가이드
│   └── reports/               # PoC 검증 결과, 개선 로그, 2026-12-01 종합 실험 보고서 원문
├── pyproject.toml             # 패키지 및 도구 설정
├── requirements.txt           # Python 의존성 목록
└── .env.example               # 환경변수 템플릿
```

## 빠른 시작

### 1. 설치 및 모델 준비

Python 3.11 이상과 [Ollama](https://ollama.com/download)가 필요합니다.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

ollama pull qwen3:8b
```

PostgreSQL 백엔드를 사용하려면 추가 드라이버를 설치한 뒤 `core/schema_postgres.sql`을 적용합니다.

```powershell
pip install "psycopg[binary]>=3.2.0"
```

### 2. 환경변수 설정

`.env.example`을 참고해 필요한 환경변수를 현재 셸 세션에 설정합니다.

```powershell
$env:OLLAMA_URL = "http://127.0.0.1:11434"
$env:CARD_MODEL = "qwen3:8b"
$env:LINE_CHANNEL_SECRET = "<Messaging API 채널 시크릿>"
$env:LINE_LOGIN_CHANNEL_ID = "<LINE Login 채널 ID>"
$env:LIFF_ID_LIVE = "<라이브 카드 LIFF ID>"
$env:LIVE_PREFIX_MODE = "1"
```

### 3. 통합 서버 실행

```powershell
python -m uvicorn core.server:app --host 127.0.0.1 --port 8000
```

- LINE 웹훅: `POST /callback`, 수신 통계: `GET /stats`
- LIFF 페이지: `http://127.0.0.1:8000/liff/`
- 진행자 콘솔 (로컬 전용): `http://127.0.0.1:8000/demo/`
- 듀얼 모니터 부스 쇼케이스 실행: `powershell -NoProfile -File scripts/start_showcase.ps1 -Windowed`

자세한 시연 절차와 터널 연동 방법은 [docs/DEMO.md](docs/DEMO.md)를 참고하세요.

## 주요 실험 결과 요약

세부 실험 조건과 전체 표는 [docs/reports/실험결과_2026-12-01.md](docs/reports/실험결과_2026-12-01.md)에 원문 그대로 보관되어 있습니다.

1. **추출 파이프라인 개선 (PoC 2개 대화, 정답 18항목, `qwen3:8b`)**
   - `t0.0_single_rule`: 상태 정확도 `0.98 ± 0.03` (다수결 `1.00`), 치명적 오표시 `0`, 재현율(recall) `1.00`, 담당자/대상 정확도 `0.88 -> 1.00`
   - `t0.7_single_rule`: 상태 정확도 `0.85 -> 0.91`, 치명적 오표시 `0.33 -> 0`, 담당자/대상 정확도 `0.83 -> 1.00`
2. **흐리는 표현 확정 금지 벤치마크 (4개 언어 28개 독립 케이스)**
   - 전체 규칙 적용 시 완곡/연기/인사치레 확정 오표시 `0/48 (0.000)`, 명시적 확정 대조군 보존 `8/8 (1.000)`
3. **번역 방식 비교 (4개 언어 `ko, ja, en, zh`)**
   - `B_ext_then_tr` (CORE, 추출 후 번역): `status_acc 1.00`, 상태 뒤집힘 `0.00`, 치명적 오표시 `0`, 4언어 총 `25.3초`
   - `A_tr_then_ext` (번역 후 추출): `status_acc 0.76`, 흐리는 표현 확정 오표시 `0.29`, 4언어 총 `142.6초`
   - `C_direct_lang` (직접 목표 언어 추출): `status_acc 0.86`, 상태 뒤집힘 `0.14`, 4언어 총 `76.0초`
4. **다중 로컬 LLM 비교 (4B~14B, 총 9종) 및 규칙 절제 (개발 프록시 24개)**
   - `qwen3:8b` + 승격 규칙(`R1~R13 + R2c`)이 `status_acc 0.741`, `person_acc 0.881`, 완곡 확정 `0.000`, 스키마 오류 `0건`, 100% GPU(`14.7초`)로 최적 균형을 달성했습니다. (개발 24개 수치는 임시 AI 교차 라벨 프록시 기준이며, 최종 평가는 팀 교차 라벨링 후 봉인된 평가 세트 36개로 수행할 예정입니다.)

## 평가 도구 및 테스트 실행

### 단위 및 통합 테스트

```powershell
python -X utf8 -m unittest discover -s tests -v
```

### 시나리오 형식 검증 및 평가 하네스

```powershell
# 120개 시나리오 형식 검사
python -X utf8 -m eval_tools.validate

# 참조 대화 추출 품질 비교 평가
python -X utf8 -m eval_tools.run_eval --files data/sample_conversation.json data/heldout_conversation.json --seeds 1,2,3 --compare

# 흐리는 표현 28개 독립 벤치마크
python -X utf8 -m eval_tools.run_hedge_eval --builtin --seeds 1,2

# 팀 블라인드 교차 라벨링 웹 UI (로컬 전용)
python -X utf8 -m eval_tools.label_ui --port 8010
```

## 과거 기록 보관

저장소 구조 정리 직전(`booth-demo` 병합 완료 시점, 과거 PoC 원시 실행 로그 `poc2_runs`~`poc4_runs` 포함) 스냅샷은 Git 태그 `archive/pre-cleanup-2026-12-01`에 보존되어 있습니다.
