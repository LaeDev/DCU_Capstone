"""실제 카드 파이프라인을 실제 LLM으로 확인하는 데모.

sample_conversation.json을 "이름: 내용" 형식(시험 모드)의 그룹 메시지로 임시 DB에 넣고,
민수(ko)·Yuki(ja)·Alex(en) 각자의 카드를 만든다. 결과: poc4_runs/live_demo_<이름>.json
실행: python live_card_demo.py
"""
import json
import os
import sqlite3
import tempfile

import live_card

conv = json.load(open("sample_conversation.json", encoding="utf-8"))
db = os.path.join(tempfile.mkdtemp(prefix="livedemo_"), "messages.db")
con = sqlite3.connect(db)
con.execute("CREATE TABLE messages(webhook_event_id TEXT PRIMARY KEY, group_id TEXT, user_id TEXT, message_id TEXT, text TEXT, ts INTEGER, is_redelivery INTEGER, quoted_message_id TEXT)")
for i, m in enumerate(conv["messages"]):
    con.execute("INSERT INTO messages(webhook_event_id, group_id, user_id, message_id, text, ts, is_redelivery, quoted_message_id) VALUES(?,?,?,?,?,?,0,NULL)", (f"E{i}", "GDEMO", "U_tester", f"M{i}", f"{m['user']}: {m['text']}", 1_700_000_000_000 + i * 60_000))
con.commit()
os.makedirs("poc4_runs", exist_ok=True)
for viewer in ("민수", "Yuki", "Alex"):
    card = live_card.make_card(db, "GDEMO", viewer, names={}, mode="recent", prefix_mode=True)
    json.dump(card, open(f"poc4_runs/live_demo_{viewer}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"== {viewer} ({card['lang']}) extract {card['seconds']['extract']}s translate {card['seconds']['translate']}s window {card['window']['count']} rules {card['rules_log']} warning {card['warning']}")
    for s in card["sections"]:
        for it in s["items"]:
            print(f"  [{s['key']}] {it['status']:9} ({it['source']}) {it['text'][:70]} | ev {it['evidence']}")