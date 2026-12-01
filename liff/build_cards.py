"""카드 쇼케이스 데이터(cards.json) 생성.

같은 방·같은 시각이라도 사람마다 언어와 담기는 항목이 다른 카드를 보여주는 데모다.
카드 내용은 sample_conversation.json의 정답(사람이 단 상태)을 바탕으로 사람이 작성한 예시이며 모델 출력이 아니다.
근거 메시지 원문은 sample_conversation.json에서 그대로 가져온다.

실행: python liff/build_cards.py  -> liff/cards.json
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "..", "data", "sample_conversation.json"), encoding="utf-8") as _f:
    conv = json.load(_f)

BUDGET, VOTE, HEDGE = [101, 102, 103, 105], [107, 108, 109, 110, 111, 113, 114, 115], [112, 114]
AIRPORT, REST, STAY, USJ = [125, 126, 127, 128], [117, 118], [119], [123, 124]

personas = {
    "민수": {"lang": "ko", "sections": [
        {"title": "내게 온 질문", "items": [
            {"status": "open", "text": "Yuki가 여권 유효기간을 확인했는지 물었어요. 내년 3월 만료면 위험할 수 있대요. 아직 답하지 않았어요.", "evidence": [116]}]},
        {"title": "아직 안 정해진 것", "items": [
            {"status": "open", "text": "이동 수단: 전철 vs 렌터카 3:3 동률 (내 표: 렌터카)", "evidence": VOTE},
            {"status": "check", "text": "Haruto의 「レンタカーは検討します」는 '검토하겠다'로 직역되지만 완곡한 거절일 수 있어요. 3:3은 이를 렌터카 찬성으로 센 결과예요.", "evidence": HEDGE},
            {"status": "open", "text": "공항 이동: 리무진은 시간이 안 맞아 제외, 전철 제안이 있지만 합의는 없어요.", "evidence": AIRPORT},
            {"status": "hold", "text": "2일차 식당은 월요일에 다시 정하기로 했어요.", "evidence": REST}]},
        {"title": "없는 사이 정해진 것", "items": [
            {"status": "confirmed", "text": "1인 예산 상한 45만 원 (Alex·Yuki·지은 동의)", "evidence": BUDGET},
            {"status": "confirmed", "text": "지은 — 숙소 예약, 금요일까지", "evidence": STAY},
            {"status": "confirmed", "text": "Emma — USJ 티켓 가격 확인, 수요일까지", "evidence": USJ}]}]},
    "Yuki": {"lang": "ja", "sections": [
        {"title": "決まったこと", "items": [
            {"status": "confirmed", "text": "予算の上限は1人45万ウォンに確定（Alex・지은さんも同意）", "evidence": BUDGET},
            {"status": "confirmed", "text": "宿の予約は지은さんが金曜日までに", "evidence": STAY}]},
        {"title": "あなたの質問への返事待ち", "items": [
            {"status": "open", "text": "민수さんへのパスポート有効期限の質問に、まだ返事がありません。", "evidence": [116]}]},
        {"title": "まだ決まっていないこと", "items": [
            {"status": "open", "text": "電車かレンタカーか、3対3で同数（あなたは電車）", "evidence": VOTE},
            {"status": "check", "text": "Harutoさんの「検討します」をレンタカー賛成として数えている人がいます。", "evidence": HEDGE},
            {"status": "open", "text": "空港からの移動：あなたの電車案に、まだ合意はありません。", "evidence": AIRPORT},
            {"status": "hold", "text": "2日目のレストランは月曜日に再検討", "evidence": REST}]}]},
    "Alex": {"lang": "en", "sections": [
        {"title": "Still undecided", "items": [
            {"status": "open", "text": "Train vs rental car is tied 3–3 (your vote: train).", "evidence": VOTE},
            {"status": "check", "text": "Haruto's 「レンタカーは検討します」 literally means \"I'll consider it\" but is often a polite no. The 3–3 count treats it as a yes.", "evidence": HEDGE},
            {"status": "hold", "text": "Day-2 restaurants: revisit on Monday.", "evidence": REST}]},
        {"title": "Waiting on replies to you", "items": [
            {"status": "open", "text": "You asked Haruto whether he's joining on day 3. No answer yet.", "evidence": [130]},
            {"status": "open", "text": "You asked if the airport transfer is still open. Yuki suggested the train, Haruto said \"probably train\". No agreement yet.", "evidence": AIRPORT}]},
        {"title": "Decided", "items": [
            {"status": "confirmed", "text": "Budget cap: 450k won per person.", "evidence": BUDGET},
            {"status": "confirmed", "text": "Emma checks USJ ticket prices by Wednesday (you asked).", "evidence": USJ}]}]},
}

used = {e for p in personas.values() for s in p["sections"] for it in s["items"] for e in it["evidence"]}
msgs = {m["id"]: m for m in conv["messages"]}
missing = used - set(msgs)
assert not missing, f"샘플 대화에 없는 메시지 id: {missing}"

out = {
    "room": "오사카 여행 🇰🇷🇯🇵🇺🇸",
    "message_count": len(conv["messages"]),
    "participants": conv["participants"],
    "messages": [{"id": m["id"], "user": m["user"], "lang": conv["participants"][m["user"]], "text": m["text"]} for m in conv["messages"]],
    "personas": personas,
}
with open(os.path.join(HERE, "cards.json"), "w", encoding="utf-8", newline="\n") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print("cards.json:", len(personas), "personas,", len(used), "evidence messages")
