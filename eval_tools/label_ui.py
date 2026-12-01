"""평가 시나리오 교차 정답 표시 웹 도구 (로컬 전용, 127.0.0.1).

팀원 3명(한형빈·김기범·정서현)이 JSON을 손으로 편집하지 않고 브라우저에서
자기 배정 시나리오(80개)만 블라인드로 교차 표시하고, 저장 즉시 validate.py 규칙으로 검사한다.

실행 (저장소 폴더에서):
  python -X utf8 eval_tools/label_ui.py --port 8010
  -> http://127.0.0.1:8010/
"""
import argparse
import csv
import json
import os
import sys
import tempfile

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from eval_tools import agreement, validate  # noqa: E402
from eval_tools.common import MEMBERS, NO_TARGET, STATUSES, TYPES, label_files, load, paths, save  # noqa: E402


class LabelPayload(BaseModel):
    annotator: str
    labels: dict
    missing_items_note: str = ""


def _read_assignments(root=None):
    af = os.path.join(paths(root)["root"], "assignments.csv")
    rows = []
    if not os.path.exists(af):
        return rows
    with open(af, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            rows.append({
                "scenario_id": r["scenario_id"].strip(),
                "creator": r["creator"].strip(),
                "annotators": [r["annotator_1"].strip(), r["annotator_2"].strip()],
            })
    return rows


def _label_path(sid, annotator, root=None):
    return os.path.join(paths(root)["labels"], f"{sid}.{annotator}.json")


def _assigned_map(root=None):
    return {r["scenario_id"]: r for r in _read_assignments(root)}


def _check_access(sid, annotator, root=None):
    if annotator not in MEMBERS:
        raise HTTPException(400, f"표시자는 {MEMBERS} 중 하나여야 합니다")
    amap = _assigned_map(root)
    row = amap.get(sid)
    if row is None:
        raise HTTPException(404, f"배정표에 없는 시나리오: {sid}")
    if row["creator"] == annotator:
        raise HTTPException(403, "작성자는 자기 시나리오에 정답을 표시할 수 없습니다")
    if annotator not in row["annotators"]:
        raise HTTPException(403, f"{annotator}에게 배정되지 않은 시나리오입니다")
    sp = os.path.join(paths(root)["scen"], f"{sid}.json")
    if not os.path.exists(sp):
        raise HTTPException(404, f"시나리오 파일이 없습니다: {sid}.json")
    return row, load(sp)


def create_app(root=None):
    app = FastAPI(title="CORE 평가 시나리오 교차 라벨링")

    @app.get("/", response_class=HTMLResponse)
    def index():
        return HTML_PAGE

    @app.get("/api/members")
    def get_members():
        return {"members": MEMBERS, "types": TYPES, "statuses": STATUSES, "no_target": NO_TARGET}

    @app.get("/api/assigned")
    def get_assigned(annotator: str):
        if annotator not in MEMBERS:
            raise HTTPException(400, f"표시자는 {MEMBERS} 중 하나여야 합니다")
        p = paths(root)
        out = []
        for r in _read_assignments(root):
            if r["creator"] == annotator or annotator not in r["annotators"]:
                continue
            sid = r["scenario_id"]
            sp = os.path.join(p["scen"], f"{sid}.json")
            if not os.path.exists(sp):
                continue
            sc = load(sp)
            lp = _label_path(sid, annotator, root)
            done = False
            if os.path.exists(lp):
                err, _ = validate.check_label(lp, sc, {it["gid"] for it in sc.get("items") or []}, sc.get("participants") or {}, r["annotators"])
                done = len(err) == 0
            out.append({
                "scenario_id": sid,
                "topic": sc.get("topic", ""),
                "n_messages": len(sc.get("messages") or []),
                "n_items": len(sc.get("items") or []),
                "langs": sorted(set((sc.get("participants") or {}).values())),
                "done": done,
            })
        return {"annotator": annotator, "total": len(out), "done": sum(x["done"] for x in out), "scenarios": out}

    @app.get("/api/scenario/{sid}")
    def get_scenario(sid: str, annotator: str):
        _, sc = _check_access(sid, annotator, root)
        # 블라인드 보장: 시나리오 원문과 본인 기존 표시만 반환 (타 표시자 라벨·작성 의도 메모는 절대 포함하지 않음)
        clean_items = [{"gid": it["gid"], "anchor_ids": it["anchor_ids"], "description": it["description"]}
                       for it in sc.get("items") or []]
        lp = _label_path(sid, annotator, root)
        existing = load(lp) if os.path.exists(lp) else {"scenario_id": sid, "annotator": annotator, "labels": {}, "missing_items_note": ""}
        return {
            "scenario_id": sid,
            "topic": sc.get("topic", ""),
            "participants": sc.get("participants") or {},
            "messages": sc.get("messages") or [],
            "items": clean_items,
            "hedges": sc.get("hedges") or [],
            "my_label": {
                "labels": existing.get("labels") or {},
                "missing_items_note": existing.get("missing_items_note") or "",
            },
        }

    @app.post("/api/label/{sid}")
    def save_label(sid: str, payload: LabelPayload):
        row, sc = _check_access(sid, payload.annotator, root)
        gids = {it["gid"] for it in sc.get("items") or []}
        parts = sc.get("participants") or {}
        doc = {
            "scenario_id": sid,
            "annotator": payload.annotator,
            "labels": payload.labels,
            "missing_items_note": payload.missing_items_note.strip(),
        }
        # 저장 전 validate.check_label 로 형식 오류 0건 검증
        fd, tmp = tempfile.mkstemp(prefix="lbl_", suffix=".json", dir=paths(root)["labels"] if os.path.isdir(paths(root)["labels"]) else None)
        os.close(fd)
        try:
            save(doc, tmp)
            err, warn = validate.check_label(tmp, sc, gids, parts, row["annotators"])
            if err:
                raise HTTPException(400, {"errors": err, "warnings": warn})
            lp = _label_path(sid, payload.annotator, root)
            save(doc, lp)
            return {"ok": True, "path": lp, "warnings": warn}
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    @app.get("/api/progress")
    def get_progress():
        rows = _read_assignments(root)
        p = paths(root)
        by_member = {m: {"assigned": 0, "done": 0} for m in MEMBERS}
        both_done = 0
        for r in rows:
            sid = r["scenario_id"]
            sp = os.path.join(p["scen"], f"{sid}.json")
            if not os.path.exists(sp):
                continue
            sc = load(sp)
            gids = {it["gid"] for it in sc.get("items") or []}
            parts = sc.get("participants") or {}
            ok_cnt = 0
            for who in r["annotators"]:
                if who not in by_member:
                    continue
                by_member[who]["assigned"] += 1
                lp = _label_path(sid, who, root)
                if os.path.exists(lp):
                    err, _ = validate.check_label(lp, sc, gids, parts, r["annotators"])
                    if not err:
                        by_member[who]["done"] += 1
                        ok_cnt += 1
            if ok_cnt >= 2:
                both_done += 1
        data = agreement.collect(root)
        kappa = agreement.kappa_report(data) if data else {}
        return {"total_scenarios": len(rows), "both_labeled": both_done, "by_member": by_member, "kappa": kappa}

    return app


HTML_PAGE = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>CORE 교차 정답 표시 도구</title>
<style>
:root{--bg:#f4f5f7;--card:#fff;--ink:#16181d;--sub:#5d6470;--line:#dfe3e8;--accent:#06c755;
 --ok:#0a7d3b;--ok-bg:#e3f6ea;--open:#8a5a00;--open-bg:#fff2d6;--hold:#4a5160;--hold-bg:#eceef2;--check:#a3261f;--check-bg:#fde5e3;--hi:#fff3b0}
@media (prefers-color-scheme:dark){:root{--bg:#0f1114;--card:#1a1d22;--ink:#eef0f3;--sub:#a1a8b3;--line:#2b3038;
 --ok:#6fd99a;--ok-bg:#16301f;--open:#f2c766;--open-bg:#33290f;--hold:#c2c8d1;--hold-bg:#262a31;--check:#ff9a91;--check-bg:#3a1a18;--hi:#5c4b00}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 -apple-system,BlinkMacSystemFont,"Noto Sans KR","Noto Sans JP",sans-serif}
header{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:12px 18px;background:var(--card);border-bottom:1px solid var(--line);position:sticky;top:0;z-index:10}
header h1{font-size:17px;margin:0;margin-right:8px}
select,button,textarea{font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:8px;padding:6px 10px}
button{cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700}
button.active{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700}
.muted{color:var(--sub);font-size:13px}
.wrap{display:grid;grid-template-columns:minmax(340px,1.05fr) minmax(360px,1fr);gap:14px;padding:14px 18px;max-width:1440px;margin:0 auto}
@media (max-width:920px){.wrap{grid-template-columns:1fr}}
.panel{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.chat{max-height:calc(100vh - 140px);overflow:auto;position:sticky;top:70px}
.msg{padding:7px 9px;border-radius:8px;border-top:1px solid var(--line);font-size:14px}
.msg:first-child{border-top:0}
.msg.anchor{background:var(--hi);border-left:4px solid var(--accent)}
.id{font-size:12px;color:var(--sub);margin-right:6px;font-variant-numeric:tabular-nums}
.chip{display:inline-block;font-size:11px;font-weight:700;padding:1px 6px;border-radius:5px;background:var(--hold-bg);color:var(--hold);margin-right:6px}
.who{font-weight:700;margin-right:6px}
.hedge{background:var(--check-bg);color:var(--check);font-size:11px;font-weight:700;padding:1px 6px;border-radius:5px;margin-left:6px}
.item{border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:10px}
.item.focused{border-color:var(--accent);box-shadow:0 0 0 2px #06c75533}
.row{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center}
.row label{font-size:12px;color:var(--sub);min-width:42px}
.row button{padding:5px 10px;font-size:13px;border-radius:999px}
.guide{font-size:12.5px;color:var(--sub);background:var(--bg);padding:10px;border-radius:8px;margin-bottom:12px}
.guide b{color:var(--ink)}
.toast{font-size:13px;margin-left:auto}
.err{color:var(--check);font-weight:700}
.ok{color:var(--ok);font-weight:700}
table{width:100%;border-collapse:collapse;font-size:14px;margin-top:8px}
th,td{border-top:1px solid var(--line);padding:6px 8px;text-align:left}
</style>
</head>
<body>
<header>
 <h1>CORE 교차 라벨링</h1>
 <select id="who" aria-label="표시자 선택"></select>
 <select id="filter" aria-label="필터"><option value="todo">미완료만</option><option value="all">배정 전체</option></select>
 <select id="sid" aria-label="시나리오 선택" style="min-width:220px"></select>
 <button id="prev" type="button">◀ 이전</button>
 <button id="next" type="button">다음 ▶</button>
 <button id="saveBtn" class="primary" type="button">저장 후 다음 (Alt+S)</button>
 <button id="progBtn" type="button">진행 현황</button>
 <span id="stat" class="muted"></span>
 <span id="toast" class="toast"></span>
</header>
<div id="progView" style="display:none;max-width:960px;margin:16px auto;padding:0 18px">
 <div class="panel"><h2>전체 라벨링 진행 현황 (블라인드)</h2><div id="progBody" class="muted">불러오는 중…</div></div>
</div>
<div id="workView" class="wrap">
 <section class="panel chat">
  <h2 id="topic" style="margin:0 0 8px;font-size:15px">시나리오를 선택하세요</h2>
  <div id="parts" class="muted" style="margin-bottom:8px"></div>
  <div id="chat"></div>
 </section>
 <section class="panel">
  <div class="guide">
   <b>종류</b>: question(특정인 질문·요청) · task(맡은 일) · decision(여럿이 정하는 사안)<br>
   <b>상태</b>: 확정(2명+ 동의/담당자 명시 수락) · 보류(명시적 연기) · 미결(합의 없음/동률/미답) · 확인 필요(흐리는 답만 있음)
  </div>
  <div id="items"></div>
  <div style="margin-top:10px">
   <div class="muted" style="margin-bottom:4px">빠진 항목 메모 (선택)</div>
   <textarea id="note" rows="2" style="width:100%" placeholder="작성자가 빠뜨린 항목이 있으면 메시지 #id와 함께 적으세요"></textarea>
  </div>
 </section>
</div>
<script>
const $ = id => document.getElementById(id);
let META, LIST = [], CUR = null, FORM = {}, FOCUS_GID = null;
const api = async (url, opts) => {
  const r = await fetch(url, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail || r.status));
  return j;
};
function msgToast(txt, cls="muted"){ $("toast").className = "toast " + cls; $("toast").textContent = txt; }

async function loadList(keepSid=null){
  const who = $("who").value;
  const d = await api(`/api/assigned?annotator=${encodeURIComponent(who)}`);
  $("stat").textContent = `${d.done}/${d.total} 완료`;
  const flt = $("filter").value;
  LIST = flt === "todo" ? d.scenarios.filter(s => !s.done) : d.scenarios;
  if (!LIST.length && flt === "todo") LIST = d.scenarios;
  $("sid").replaceChildren(...LIST.map(s => {
    const o = document.createElement("option");
    o.value = s.scenario_id;
    o.textContent = `${s.done ? "✓ " : "○ "}${s.scenario_id} (${s.n_items}항목) ${s.topic.slice(0,22)}`;
    return o;
  }));
  if (keepSid && LIST.some(s => s.scenario_id === keepSid)) $("sid").value = keepSid;
  if ($("sid").value) await loadScenario($("sid").value);
  else { $("topic").textContent = "표시할 시나리오가 없습니다."; $("chat").replaceChildren(); $("items").replaceChildren(); }
}

function drawChat(){
  const anchors = new Set((CUR.items.find(it => it.gid === FOCUS_GID) || {}).anchor_ids || []);
  const hmap = Object.fromEntries((CUR.hedges || []).map(h => [h.message_id, h.expression || "흐리는 표현"]));
  $("chat").replaceChildren(...CUR.messages.map(m => {
    const div = document.createElement("div");
    div.className = "msg" + (anchors.has(m.id) ? " anchor" : "");
    div.dataset.mid = m.id;
    const rt = m.reply_to ? ` ↩#${m.reply_to}` : "";
    const lang = CUR.participants[m.user] || "?";
    div.innerHTML = `<span class="id">#${m.id}${rt}</span><span class="chip">${lang}</span><span class="who"></span>`;
    div.querySelector(".who").textContent = m.user;
    div.append(document.createTextNode(m.text));
    if (hmap[m.id]) { const s = document.createElement("span"); s.className = "hedge"; s.textContent = "흐림: " + hmap[m.id]; div.append(s); }
    return div;
  }));
  const first = $("chat").querySelector(".msg.anchor");
  if (first) first.scrollIntoView({block:"nearest"});
}

function drawItems(){
  const targets = [META.no_target, ...Object.keys(CUR.participants)];
  $("items").replaceChildren(...CUR.items.map(it => {
    const cur = FORM[it.gid] || (FORM[it.gid] = {type:"", status:"", target: META.no_target});
    const box = document.createElement("div");
    box.className = "item" + (FOCUS_GID === it.gid ? " focused" : "");
    box.onclick = () => { if (FOCUS_GID !== it.gid){ FOCUS_GID = it.gid; drawChat(); drawItems(); } };
    const head = document.createElement("div");
    head.innerHTML = `<b>${it.gid}</b> <span class="muted">근거 #${it.anchor_ids.join(", #")}</span> — `;
    head.append(document.createTextNode(it.description));
    box.append(head);

    const mkRow = (label, vals, field) => {
      const r = document.createElement("div"); r.className = "row";
      const lb = document.createElement("label"); lb.textContent = label; r.append(lb);
      for (const v of vals){
        const b = document.createElement("button"); b.type = "button";
        b.textContent = v; if (cur[field] === v) b.className = "active";
        b.onclick = ev => { ev.stopPropagation(); cur[field] = v; FOCUS_GID = it.gid; drawChat(); drawItems(); };
        r.append(b);
      }
      return r;
    };
    box.append(mkRow("종류", META.types, "type"));
    box.append(mkRow("상태", META.statuses, "status"));
    box.append(mkRow("대상", targets, "target"));
    return box;
  }));
}

async function loadScenario(sid){
  CUR = await api(`/api/scenario/${encodeURIComponent(sid)}?annotator=${encodeURIComponent($("who").value)}`);
  FORM = {};
  for (const it of CUR.items){
    const prev = CUR.my_label.labels[it.gid] || {};
    FORM[it.gid] = {type: prev.type || "", status: prev.status || "", target: prev.target || META.no_target};
  }
  FOCUS_GID = CUR.items[0]?.gid || null;
  $("topic").textContent = `${CUR.scenario_id} · ${CUR.topic}`;
  $("parts").textContent = "참여자: " + Object.entries(CUR.participants).map(([k,v])=>`${k}(${v})`).join(", ");
  $("note").value = CUR.my_label.missing_items_note || "";
  drawChat(); drawItems(); msgToast("");
}

async function saveCurrent(goNext=true){
  if (!CUR) return;
  try{
    await api(`/api/label/${encodeURIComponent(CUR.scenario_id)}`, {
      method:"POST", headers:{"Content-Type":"application/json"},
      body: JSON.stringify({annotator: $("who").value, labels: FORM, missing_items_note: $("note").value})
    });
    msgToast(`${CUR.scenario_id} 저장 완료`, "ok");
    const idx = LIST.findIndex(s => s.scenario_id === CUR.scenario_id);
    const nextSid = goNext && LIST[idx + 1] ? LIST[idx + 1].scenario_id : CUR.scenario_id;
    await loadList(nextSid);
  }catch(e){ msgToast("저장 실패: " + e.message, "err"); }
}

async function showProgress(){
  const on = $("progView").style.display === "none";
  $("progView").style.display = on ? "block" : "none";
  $("workView").style.display = on ? "none" : "grid";
  if (!on) return;
  const p = await api("/api/progress");
  let html = `<p>전체 시나리오 <b>${p.total_scenarios}</b>개 · 2명 모두 표시 완료 <b>${p.both_labeled}</b>개</p><table><tr><th>표시자</th><th>완료 / 배정</th></tr>`;
  for (const [m, v] of Object.entries(p.by_member)) html += `<tr><td>${m}</td><td>${v.done} / ${v.assigned}</td></tr>`;
  html += "</table>";
  if (Object.keys(p.kappa).length){
    html += "<h3>현재 플라이스 카파</h3><table><tr><th>항목</th><th>카파</th><th>관측 일치</th><th>우연 일치</th><th>항목 수</th></tr>";
    for (const [fld, r] of Object.entries(p.kappa)) html += `<tr><td>${fld}</td><td>${r.kappa == null ? "-" : r.kappa.toFixed(3)}</td><td>${r.observed.toFixed(3)}</td><td>${r.chance.toFixed(3)}</td><td>${r.items}</td></tr>`;
    html += "</table>";
  }
  $("progBody").innerHTML = html;
}

async function init(){
  META = await api("/api/members");
  $("who").replaceChildren(...META.members.map(m => { const o = document.createElement("option"); o.value = o.textContent = m; return o; }));
  $("who").onchange = () => loadList();
  $("filter").onchange = () => loadList();
  $("sid").onchange = () => loadScenario($("sid").value);
  $("prev").onclick = () => { const i = LIST.findIndex(s => s.scenario_id === $("sid").value); if (i > 0){ $("sid").value = LIST[i-1].scenario_id; loadScenario($("sid").value); } };
  $("next").onclick = () => { const i = LIST.findIndex(s => s.scenario_id === $("sid").value); if (i >= 0 && i + 1 < LIST.length){ $("sid").value = LIST[i+1].scenario_id; loadScenario($("sid").value); } };
  $("saveBtn").onclick = () => saveCurrent(true);
  $("progBtn").onclick = showProgress;
  document.addEventListener("keydown", e => { if (e.altKey && e.key.toLowerCase() === "s"){ e.preventDefault(); saveCurrent(true); } });
  await loadList();
}
init();
</script>
</body>
</html>
"""


def main(argv=None):
    ap = argparse.ArgumentParser(description="CORE 교차 정답 표시 로컬 웹 도구")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--root", default=None)
    a = ap.parse_args(argv)
    import uvicorn
    print(f"교차 라벨링 도구 시작: http://127.0.0.1:{a.port}/")
    uvicorn.run(create_app(a.root), host="127.0.0.1", port=a.port)


if __name__ == "__main__":
    main()
