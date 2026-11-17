# CORE 시연 절차 (LINE + LIFF 라이브)

LINE 그룹방에서 한·일·영으로 대화하면, 휴대폰 LIFF 카드에서 사람마다 자기 언어로 정리된 카드를 보여 준다. 노트북은 진행자 콘솔과 비교 화면을 띄운다.

## 화면

| 주소 (서버 노트북에서만 열림) | 용도 |
|---|---|
| `http://localhost:8000/demo/` | 진행자 콘솔: Ollama·LINE 설정·터널 주소·메시지 수신 상태, 카드 미리 만들기, 리허설 기록 초기화, 시연 순서 체크 |
| `http://localhost:8000/demo/cards.html` | 같은 대화를 참여자마다 어떻게 보는지 나란히 |
| `http://localhost:8000/demo/hedge.html` | 「前向きに検討します」 같은 흐리는 말이 '확정'이 되지 않는 것 |
| `http://localhost:8000/demo/eval.html` | 평가 하네스 결과(규칙 켬/끔, 다수결, temperature) |
| 휴대폰 LINE의 LIFF 라이브 카드 | 실제 사용자 화면 |

`/demo`와 `/api/demo`는 터널로 들어온 요청을 막는다(그룹 메시지를 보여 주고 LLM을 돌리기 때문).

## 시작 명령 (사용자 PowerShell 창에서)

Ollama (꺼져 있을 때만):
```powershell
powershell -NoProfile -File F:\DCU_Capstone_Env\start_ollama.ps1
```

터널 — **한 번만 켜고 시연이 끝날 때까지 끄지 않는다** (다시 켜면 주소가 바뀌어 LINE 콘솔을 다시 고쳐야 함):
```powershell
powershell -NoProfile -File F:\DCU_Capstone_Env\start_poc_server.ps1 -TunnelOnly
```

서버 — 비밀 값은 파일에 쓰지 않고 이 창에서 넣는다:
```powershell
. F:\DCU_Capstone_Env\env.ps1
$env:LINE_CHANNEL_SECRET = "<Messaging API 채널 시크릿>"
$env:LINE_LOGIN_CHANNEL_ID = "<LINE Login 채널 ID>"
$env:LIFF_ID_LIVE = "<라이브 카드 LIFF ID>"; $env:LIFF_ID_CARD = "<쇼케이스 LIFF ID>"; $env:LIFF_ID_WEBGPU = "<WebGPU LIFF ID>"
$env:LIVE_PREFIX_MODE = "1"   # 휴대폰 한 대로 여러 사람 흉내: "이름: 내용"
powershell -NoProfile -File F:\DCU_Capstone_Env\start_poc_server.ps1 -ServerOnly
```

서버만 다시 켤 때 (터널은 그대로):
```powershell
Get-NetTCPConnection -LocalPort 8000 -State Listen | ForEach-Object { Stop-Process -Id $_.OwningProcess }
powershell -NoProfile -File F:\DCU_Capstone_Env\start_poc_server.ps1 -ServerOnly
```

## 타임라인

| 언제 | 할 일 | 확인 |
|---|---|---|
| T-60 | 터널 켜기 → 콘솔의 주소 4개를 LINE Developers에 붙여 넣기 (Webhook URL, LIFF 엔드포인트 3개) → Webhook **Verify** | Verify 성공 |
| T-60 | 위 명령으로 8000번 서버 켜기 | 콘솔 상단 4칸이 초록 |
| T-45 | 휴대폰 확인: LIFF는 채널이 "개발 중"이라 **관리자·테스터만** 열린다. 팀원 휴대폰을 쓰려면 테스터로 추가 | 각 휴대폰에서 LIFF 열림 |
| T-30 | 콘솔 **리허설 기록 초기화** (DB 백업 후 '카드를 연 시각'만 지움). 가장 깔끔한 방법은 새 그룹방에 봇 초대 | 카드 연 기록 0개 |
| T-15 | 그룹방에 아래 대본 보내기 | 콘솔 '최근 받은 메시지'에 들어옴 |
| T-10 | 콘솔 **카드 미리 만들기** → 사람별 카드 화면 확인 | 5명 카드 준비됨 |
| T-5 | 휴대폰에서 LIFF 카드 한 번 열기 (로그인 확인) | 카드 나옴 |

## 그룹방 대본 (시험 모드, 한 줄씩 보내기)

```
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

이 대본은 리허설에서 쓴 대화와 같아서 결과를 미리 알 수 있다. 대본을 바꾸면 반드시 한 번 리허설한다.

## 시연 흐름 (약 5분)

1. **문제** (그룹방 화면): 세 언어가 섞인 대화. "자리를 비웠다 돌아오면 뭐가 정해졌는지 알기 어렵다."
2. **휴대폰 LIFF 카드**: Chris → 서준 → Aya 순서로 사람 버튼을 눌러 보여 준다.
   - 범위는 **'최근 대화'** 버튼을 누른다. '자리를 비운 사이'는 그 사람이 마지막으로 말한 뒤라, 대본 끝에서 말한 사람(서준)은 메시지가 3개 미만이라 어차피 최근 대화로 바뀐다.
   - 서준: "내게 온 질문" 칸에 Chris의 세미나실 요청(규칙으로 잡음).
   - 카드 한 장에 10~20초 걸린다. 기다리는 동안 노트북 화면으로 설명한다.
3. **사람별 카드** (`cards.html`): 같은 대화가 사람마다 다른 칸·언어로 나오는 것.
4. **흐리는 표현** (`hedge.html`): Aya의 「前向きに検討します」가 모두에게 '확인 필요'로 보이고 확정이 아님. 이것이 최우선 지표(치명적 오표시)다.
5. **평가 결과** (`eval.html`): 미답 질문 규칙으로 상태 정확도 0.54 → 0.65. 단, 대화 2개로 잰 값이고 시나리오 100개로 다시 잴 예정이라고 말한다.

## 문제가 생기면

| 증상 | 할 일 |
|---|---|
| LIFF: "LIFF 설정이 없습니다" | 서버 창에 `LIFF_ID_LIVE`가 없음 → 넣고 서버만 재시작 |
| LIFF: "invalid token" / "token is not for this channel" | `LINE_LOGIN_CHANNEL_ID` 값 확인 |
| LIFF: "그룹 대화를 찾지 못했습니다" | 그 계정으로 그룹방에 메시지를 한 번 보내기. 콘솔 메시지 수가 느는지 확인 |
| 메시지가 콘솔에 안 들어옴 | 터널을 다시 켰다면 주소가 바뀜 → 콘솔 주소를 Webhook URL에 다시 붙이고 Verify |
| 카드가 오래 걸림·실패 | 콘솔 Ollama 칸 확인. 게임 등 GPU를 쓰는 프로그램 끄기. 실패해도 이전에 만든 카드가 "이전 결과" 표시와 함께 나온다 |
| 휴대폰이 전부 안 됨 | 노트북 `cards.html`로 시연 (미리 만든 카드) |

## 끝난 뒤
- 터널·서버 끄기. 메시지 DB는 `poc1_messages.db`, 초기화 백업은 `F:\DCU_Capstone_Env\logs\backup_*`.
