# CORE PoC — 발표 전 실행 가이드 (Windows · RTX 3080 Ti)

## PoC ② 합성 대화 → JSON 추출 (먼저 실행, 약 20분)

```powershell
# 1) Ollama 설치: https://ollama.com/download  (설치 후 자동 실행)
ollama pull qwen3:8b            # 약 5GB
# 2) 파이썬 패키지
pip install requests pydantic
# 3) 실행 (이 폴더에서)
python poc2_extract.py sample_conversation.json
```

- 출력: 처리 시간, 스키마 오류 수, 정답 Recall(9개 중 몇 개), 치명적 오표시, 간접 표현이 '확정'으로 나온 수
- `poc2_result.json`에 결과가 저장됨 → 터미널 화면을 캡처해 10번 슬라이드에 넣기
- `think` 관련 오류가 나면 Ollama를 업데이트하거나 `poc2_extract.py`의 `"think": False` 줄을 지우기
- VRAM 확인: 다른 터미널에서 `nvidia-smi`

**성공 기준(슬라이드 10과 동일)**: 스키마 오류 0 · Recall 측정됨 · 検討します(112)가 '확정'이 아님

결과가 나쁘게 나와도 그대로 보고하면 됩니다. "8B 기준선 Recall x/9, 오표시 y건 → 묶음 단위 입력과 규칙 보강으로 개선 예정"은 오히려 계획의 근거가 됩니다.

## PoC ① LINE 그룹 메시지 수신 → 저장 (시간 여유가 있을 때, 약 40분)

```powershell
pip install fastapi uvicorn
$env:LINE_CHANNEL_SECRET="채널 시크릿"
uvicorn poc1_webhook:app --port 8000
cloudflared tunnel --url http://localhost:8000     # 또는 ngrok http 8000
```

1. LINE Developers 콘솔 → Messaging API 채널 → Webhook URL에 `https://<터널주소>/callback`, Use webhook ON
2. "Allow bot to join group chats" ON → 봇을 테스트 그룹방에 초대
3. 그룹방에 메시지 50개 전송 → `http://localhost:8000/stats`에서 stored = 50 확인
4. 서버를 끈 상태로 몇 개 보낸 뒤 다시 켜서 누락·중복(duplicates_dropped)을 확인

※ PoC는 SQLite로 저장합니다. 본 개발에서 PostgreSQL로 옮깁니다.
