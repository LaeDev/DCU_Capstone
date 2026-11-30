// 시연 화면 공통: 상단 메뉴, 요소 만들기, 언어별 라벨
const LANG = {ko: "한", ja: "日", en: "EN", zh: "中"};
const ST = {ko: {confirmed: "확정", open: "미결", hold: "보류", check: "확인 필요"},
  ja: {confirmed: "確定", open: "未決", hold: "保留", check: "要確認"},
  en: {confirmed: "Decided", open: "Open", hold: "On hold", check: "Needs check"},
  zh: {confirmed: "已确定", open: "未决", hold: "暂缓", check: "需确认"}};
const KO_KEY = {"확정": "confirmed", "미결": "open", "보류": "hold", "확인 필요": "check"};
const SEC = {ko: {to_me: "내게 온 질문·요청", my_tasks: "내가 맡은 일", my_asks: "내가 요청한 것", open: "아직 안 정해진 것", decided: "정해진 것", hold: "보류"},
  ja: {to_me: "あなたへの質問・依頼", my_tasks: "あなたの担当", my_asks: "あなたの依頼", open: "まだ決まっていないこと", decided: "決まったこと", hold: "保留"},
  en: {to_me: "Asked of you", my_tasks: "Your tasks", my_asks: "Your requests", open: "Still undecided", decided: "Decided", hold: "On hold"},
  zh: {to_me: "问你的问题·请求", my_tasks: "你负责的事", my_asks: "你提出的请求", open: "还没决定的事", decided: "已决定的事", hold: "暂缓"}};
const TYPE_KO = {question: "질문", task: "할 일", decision: "결정"};
const ROLE = {ko: {owner: "담당", target: "대상"}, ja: {owner: "担当", target: "対象"}, en: {owner: "Owner", target: "To"}, zh: {owner: "负责", target: "对象"}};

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e[k] = v; else e.setAttribute(k, v);
  }
  for (const c of kids) if (c !== null && c !== undefined && c !== false) e.append(c);
  return e;
}
const langChip = l => el("span", {class: "lang", title: l}, LANG[l] || l || "?");
const badge = (key, lang = "ko") => el("span", {class: "badge " + key}, (ST[lang] || ST.ko)[key] || key);

async function api(path, opts) {
  const r = await fetch(path, opts);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || r.status);
  return j;
}

// 흐리는 표현에 형광 표시
function highlight(text, phrases) {
  const f = document.createDocumentFragment();
  if (!phrases || !phrases.length) { f.append(text); return f; }
  const re = new RegExp("(" + phrases.map(p => p.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|") + ")", "g");
  for (const part of text.split(re)) f.append(phrases.includes(part) ? el("mark", {}, part) : part);
  return f;
}

function ago(ms) {
  if (!ms) return "-";
  const s = Math.round((Date.now() - ms) / 1000);
  return s < 60 ? `${s}초 전` : s < 3600 ? `${Math.round(s / 60)}분 전` : s < 86400 ? `${Math.round(s / 3600)}시간 전` : `${Math.round(s / 86400)}일 전`;
}

function nav(active) {
  if (new URLSearchParams(location.search).has("embed")) return;  // inside auto.html: its own bar replaces the menu
  const pages = [["index.html", "진행자 콘솔"], ["auto.html", "자동 진행"], ["cards.html", "사람별 카드"], ["hedge.html", "흐리는 표현"], ["eval.html", "평가 결과"]];
  const n = el("nav", {}, el("b", {}, "CORE ", el("span", {}, "demo")));
  for (const [href, label] of pages) n.append(el("a", href === active ? {href, "aria-current": "page"} : {href}, label));
  document.body.prepend(n);
}
