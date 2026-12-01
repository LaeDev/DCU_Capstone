# CORE 시연 절차 (LINE + LIFF 라이브 및 부스 쇼케이스)

LINE 그룹방에서 한국어, 일본어, 영어, 중국어로 대화하면 휴대폰 LIFF 카드에서 참여자마다 자기 언어로 정리된 카드를 볼 수 있다. 서버 노트북에서는 진행자 콘솔, 비교 화면, 듀얼 모니터 부스 쇼케이스를 띄운다.

## 제공 화면

| 주소 (서버 컴퓨터 로컬 전용) | 용도 |
|---|---|
| `http://127.0.0.1:8000/demo/` | 진행자 콘솔: Ollama, LINE 설정, 터널 주소, 메시지 수신 상태 확인, 카드 사전 생성, 리허설 기록 초기화 |
| `http://127.0.0.1:8000/demo/auto.html` | 자동 진행: 휴대폰 카드, 사람별 카드, 흐리는 표현, 평가 결과를 순서대로 전환하며 발표 요점을 표시 (방향키 이동, Space 재생/일시정지) |
| `http://127.0.0.1:8000/demo/cards.html` | 같은 대화를 참여자마다 어떻게 보는지 나란히 비교 |
| `http://127.0.0.1:8000/demo/hedge.html` | 「前向きに検討します」 같은 흐리는 표현이 '확정'으로 오표시되지 않는 과정 비교 |
| `http://127.0.0.1:8000/demo/eval.html` | 평가 하네스 결과 (규칙 켬/끔, 다수결, temperature, 흐리는 표현/번역/주제 분할 실험 요약) |
| `http://127.0.0.1:8000/demo/stage.html` | 듀얼 모니터 부스 쇼케이스 메인 무대 화면 |
| `http://127.0.0.1:8000/demo/terminal.html` | 듀얼 모니터 부스 쇼케이스 실시간 LLM 사고 및 규칙 로그 터미널 화면 |
| 휴대폰 LINE LIFF (`/liff/live.html`) | 실제 사용자 화면 |

`/demo`와 `/api/demo` 경로는 터널이나 외부 호스트에서 들어온 요청을 차단한다(403 응답).

## 시작 명령

`main` 브랜치 최신 상태의 저장소 루트에서 실행한다. 환경변수 목록은 `.env.example`을 참고한다.

1. Ollama 기동 (꺼져 있을 때만):
```powershell
ollama serve
```

2. 터널 기동 (한 번 켜면 시연이 끝날 때까지 유지한다. 재시작하면 주소가 바뀌어 LINE 콘솔을 다시 수정해야 한다):
```powershell
New-Item -ItemType Directory -Force -Path logs | Out-Null
cloudflared tunnel --url http://127.0.0.1:8000 2>&1 | Tee-Object -FilePath logs/tunnel.log
```

3. 통합 서버 기동 (비밀 값은 파일에 쓰지 않고 현재 셸 세션에서 주입한다):
```powershell
$env:LINE_CHANNEL_SECRET = "<Messaging API 채널 시크릿>"
$env:LINE_LOGIN_CHANNEL_ID = "<LINE Login 채널 ID>"
$env:LIFF_ID_LIVE = "<라이브 카드 LIFF ID>"
$env:LIFF_ID_CARD = "<쇼케이스 LIFF ID>"
$env:LIFF_ID_WEBGPU = "<WebGPU LIFF ID>"
$env:LIVE_PREFIX_MODE = "1"   # 휴대폰 한 대로 여러 화자 흉내: "이름: 내용"
python -m uvicorn core.server:app --host 127.0.0.1 --port 8000
```

4. 듀얼 모니터 부스 쇼케이스 일괄 실행 (외부 모니터 `stage.html`, 노트북 모니터 `terminal.html`):
```powershell
powershell -NoProfile -File scripts/start_showcase.ps1
# 테스트 시 전체화면(--kiosk) 대신 일반 창으로 열려면:
powershell -NoProfile -File scripts/start_showcase.ps1 -Windowed
```

## 리허설 및 사전 점검 타임라인

| 시점 | 할 일 | 확인 기준 |
|---|---|---|
| 리허설 시작 | 터널 기동 후 콘솔에 표시된 주소를 LINE Developers 4곳(Webhook URL, LIFF 엔드포인트 3개)에 입력하고 Webhook Verify 실행 | Verify 성공 |
| 서버 기동 | `uvicorn core.server:app --host 127.0.0.1 --port 8000` 실행 | 콘솔 상단 4칸 초록 |
| 방 준비 | 새 그룹방을 만들고 봇 초대 (Messaging API '그룹 채팅 참여 허용' 활성화) | 콘솔 수신 상태 정상 |
| 대본 입력 | 새 그룹방에 아래 시험 대본 전송 (같은 방에 중복 전송하지 않음) | 콘솔 '최근 받은 메시지' 표시 |
| 기기 확인 | 시연용 휴대폰에서 LIFF 카드 열기 (개발 중 채널은 관리자/테스터 등록 필요) | 각 기기에서 카드 표시 |
| 보안 확인 | 휴대폰 브라우저로 `<터널 주소>/demo/` 접속 | 403 응답 확인 |
| 자동 준비 | `python -X utf8 scripts/demo_auto.py --at 18:00` 실행 (즉시 점검은 `--now`) | 마지막 줄 "문제 없음", 종료 코드 0 |
| T-30 | 콘솔에서 **리허설 기록 초기화** 실행 (카드 열람 시각만 초기화, 메시지는 보존) | 카드 연 기록 0개 |
| T-10 | 콘솔 상태 4칸 초록 확인 후 **카드 미리 만들기** 실행 | 참여자 전원 카드 준비 완료 |

## 그룹방 시험 대본 (LIVE_PREFIX_MODE=1, 한 줄씩 전송)

```text
서준: 이번 주 발표 리허설 언제 할까요? 목요일 저녁 어때요?
Kenji: 木曜日の夜は大丈夫です
Chris: Thursday evening works for me too
서준: 그럼 리허설은 목요일 저녁 7시로 확정!
Aya: 了解です
Chris: 서준, can you book the seminar room for Thursday?
Kenji: 発表資料の最終版は誰がまとめますか？
Aya: 私がまとめます。水曜日までに共有します
Chris: Aya, could you also send the slide template?
Aya: 前向きに検討します
Kenji: 打ち上げは来週にしましょうか
서준: 좋아요, 뒤풀이 날짜는 나중에 정해요
Chris: btw the projector cable is still missing. Who can bring one?
```

LLM 출력은 `temperature=0`에서도 실행마다 토큰 수가 조금씩 달라질 수 있다. 시연 직전에 **카드 미리 만들기**로 결과를 확인하고, 이상이 있으면 한 번 더 눌러 추출부터 다시 생성한다.

## 5분 발표 시연 흐름

1. **문제 제기 (그룹방 화면)**: 여러 언어가 섞인 대화에서 자리를 비웠다 돌아오면 무엇이 확정됐고 무엇이 미결인지 파악하기 어렵다.
2. **휴대폰 LIFF 카드 (`/liff/live.html`)**: Chris, 서준, Aya 순서로 참여자를 전환하며 같은 대화가 사람마다 다른 언어와 섹션으로 정리되는 모습을 보여 준다.
3. **사람별 카드 비교 (`/demo/cards.html`)**: 같은 시점의 대화가 참여자 역할(질문 대상, 할 일 담당자, 일반 참여자)에 따라 다르게 배치되는 구조를 비교한다.
4. **흐리는 표현 차단 (`/demo/hedge.html`)**: Aya의 「前向きに検討します」가 직역 때문에 확정으로 오인되지 않고 '확인 필요'로 분류되는 과정을 보여 준다.
5. **정량 평가 결과 (`/demo/eval.html`)**: 다중 모델 비교, 규칙 절제(R1~R13 + R2c), 흐리는 표현 벤치마크, 번역 방식 비교(A/B/B0/C) 결과를 제시한다.

## 문제 해결

| 증상 | 조치 |
|---|---|
| LIFF에서 "LIFF 설정이 없습니다" 출력 | 서버 실행 창에 `LIFF_ID_LIVE` 환경변수를 설정하고 서버 재시작 |
| LIFF에서 `invalid token` 또는 `token is not for this channel` 오류 | `LINE_LOGIN_CHANNEL_ID` 값 확인 |
| "그룹 대화를 찾지 못했습니다" 오류 | 해당 계정으로 그룹방에 메시지를 한 번 이상 전송한 뒤 콘솔 메시지 수 증가 확인 |
| 메시지가 콘솔에 들어오지 않음 | 터널을 다시 켠 경우 바뀐 주소를 LINE Webhook URL에 다시 등록하고 Verify 실행 |
| 카드가 오래 걸리거나 실패 | 콘솔의 Ollama 상태 확인. 실패해도 직전 성공 카드가 '이전 결과' 표시와 함께 반환됨 |
| 휴대폰 시연 불가 | 서버 노트북의 `/demo/cards.html` 또는 듀얼 모니터 쇼케이스(`/demo/stage.html`, `/demo/terminal.html`)로 대체 진행 |

## 종료 후 정리

- 터널과 서버 프로세스를 종료한다.
- 기본 메시지 DB는 `CORE_DB_PATH`(기본 `core_messages.db`), 초기화 백업은 `CORE_LOG_DIR/backup_*`(기본 `logs/backup_*`)에 저장된다.
