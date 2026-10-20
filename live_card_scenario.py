"""실제 LINE 그룹에 보낸 시나리오 대화(13개)로 4명(서준·Kenji·Chris·Aya)의 카드를 만든다.
서버 DB(poc1_messages.db)를 읽기만 한다. 결과: poc4_runs/scenario_<이름>.json
실행: python live_card_scenario.py <group_id>
"""
import json
import os
import sys

import live_card

group = sys.argv[1]
os.makedirs("poc4_runs", exist_ok=True)
for viewer in ("서준", "Kenji", "Chris", "Aya"):
    card = live_card.make_card("poc1_messages.db", group, viewer, names={}, mode="recent", prefix_mode=True)
    json.dump(card, open(f"poc4_runs/scenario_{viewer}.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"== {viewer} ({card['lang']}) extract {card['seconds']['extract']}s translate {card['seconds']['translate']}s window {card['window']['count']} warning {card['warning']}")
    for s in card["sections"]:
        for it in s["items"]:
            print(f"  [{s['key']}] {it['status']:9} ({it['source']}) {it['text'][:80]} | ev {it['evidence']}")