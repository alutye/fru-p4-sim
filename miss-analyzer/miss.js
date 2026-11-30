// FF Logs ミス解析（Web版）
// fru_miss.py と同じ判定をブラウザだけで行う。認証は FF Logs ログイン（OAuth PKCE）。
"use strict";

const AUTH_URL = "https://www.fflogs.com/oauth/authorize";
const TOKEN_URL = "https://www.fflogs.com/oauth/token";
const API_BASE = "https://ja.fflogs.com/api/v2/";  // ja: 日本語のスキル名・敵名で返る
const SITE = "https://ja.fflogs.com";
const TOKEN_KEY = "fflogs_token";

// ---------------------------------------------------------------- 判定の設定
const MISTAKE_DEBUFFS = {
  "被ダメージ上昇": "被ダメ上昇", "Vulnerability Up": "被ダメ上昇",
  "ダメージ低下": "与ダメ低下", "Damage Down": "与ダメ低下",
};
const WIPE_TAIL_MS = 5000;     // 全滅プルの終了5秒以内の死亡は「全滅時」
const MASS_DEATH_MS = 2000;    // 同じ攻撃でこの時間内に
const MASS_DEATH_MIN = 2;      // この人数以上死んだら「巻き込み死」
const POS_TRAIL_MS = 3000;     // 立ち位置図の軌跡の長さ
const POS_AFTER_MS = 300;      // 立ち位置図は、その瞬間の直後のこの時間までの記録も見て、一番近い記録を使う
const MAP_NPC_NAMES = new Set(["氷面鏡", "Frozen Mirror", "楽しみの砂時計", "Sorrow's Hourglass"]);
const HELPER_GAME_ID = 2000000;  // これ以上の gameID は見えない補助オブジェクト
const BAIT_ANGLE_TOL = 15;     // 度
const BAIT_MAX_DIST = 8;       // ヤルム
// 誘導ビーム：発生源から「一番近い人」に向けて直線のビームが出て、延長線上の人にも当たる。
// 死者が発生源→（一番近い生存者）の延長線上（中心線からこの距離以内）にいれば、その一番近い人を
// 「誘導者の可能性」とし、死者は巻き込み扱いにする。技は言語に依存しないよう gameID で指定する。
const BEAM_ABILITY_IDS = new Set([
  40235, 40292,  // 絶エデン P3 時間圧縮・絶「シンメルトン」（発生源：楽しみの砂時計）
]);
const BEAM_HALF_WIDTH = 3;     // ヤルム

const JOBS = {
  Paladin: "ナイト", Warrior: "戦士", DarkKnight: "暗黒", Gunbreaker: "ガンブレ",
  WhiteMage: "白", Scholar: "学者", Astrologian: "占星", Sage: "賢者",
  Monk: "モンク", Dragoon: "竜", Ninja: "忍者", Samurai: "侍", Reaper: "リーパー",
  Viper: "ヴァイパー", Bard: "詩人", Machinist: "機工", Dancer: "踊り子",
  BlackMage: "黒", Summoner: "召喚", RedMage: "赤", Pictomancer: "ピクト", BlueMage: "青",
};
const TANKS = new Set(["Paladin", "Warrior", "DarkKnight", "Gunbreaker"]);
const HEALERS = new Set(["WhiteMage", "Scholar", "Astrologian", "Sage"]);

// ---------------------------------------------------------------- 小物
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const mmss = (ms) => { const s = Math.max(0, Math.floor(ms / 1000)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
const job = (sub) => JOBS[sub] || sub;
const fmt = (n) => n.toLocaleString("ja-JP");
const store = {
  get(k, area = localStorage) { try { return JSON.parse(area.getItem(k)); } catch { return null; } },
  set(k, v, area = localStorage) { try { area.setItem(k, JSON.stringify(v)); } catch { /* 保存できない環境 */ } },
  del(k, area = localStorage) { try { area.removeItem(k); } catch { /* noop */ } },
};
function status(msg, isErr = false) {
  const el = $("#status");
  el.textContent = msg;
  el.className = isErr ? "status err" : "status";
}

// ---------------------------------------------------------------- 認証（PKCE）
function b64url(bytes) {
  return btoa(String.fromCharCode(...new Uint8Array(bytes))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
function redirectUri() { return location.origin + location.pathname; }

function validToken() {
  const t = store.get(TOKEN_KEY);
  return t && t.access_token && t.expires_at > Date.now() + 60000 ? t : null;
}

async function login(pendingUrl) {
  const cid = window.FFLOGS_CLIENT_ID;
  if (!cid) {
    status("管理者向け：config.js に FF Logs の Public Client ID が設定されていません。", true);
    return;
  }
  const verifier = b64url(crypto.getRandomValues(new Uint8Array(32)));
  const challenge = b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier)));
  const state = b64url(crypto.getRandomValues(new Uint8Array(16)));
  store.set("fflogs_pkce", { verifier, state, pendingUrl }, sessionStorage);
  const q = new URLSearchParams({
    client_id: cid, code_challenge: challenge, code_challenge_method: "S256",
    state, redirect_uri: redirectUri(), response_type: "code",
    scope: LOGIN_SCOPE,
  });
  location.href = `${AUTH_URL}?${q}`;
}

async function finishLogin(params) {
  const pk = store.get("fflogs_pkce", sessionStorage);
  store.del("fflogs_pkce", sessionStorage);
  history.replaceState(null, "", redirectUri() + (pk && pk.pendingUrl ? `?url=${encodeURIComponent(pk.pendingUrl)}` : ""));
  if (params.get("error")) throw new Error("FF Logs のログインがキャンセルされました");
  if (!pk || pk.state !== params.get("state")) throw new Error("ログインの確認に失敗しました。もう一度お試しください");
  const r = await fetch(TOKEN_URL, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "authorization_code", client_id: window.FFLOGS_CLIENT_ID,
      code_verifier: pk.verifier, redirect_uri: redirectUri(), code: params.get("code"),
    }),
  });
  if (!r.ok) throw new Error(`トークン取得に失敗しました（${r.status}）`);
  const j = await r.json();
  store.set(TOKEN_KEY, { access_token: j.access_token, expires_at: Date.now() + j.expires_in * 1000, api: "user", scope: LOGIN_SCOPE });
  return pk.pendingUrl;
}

function logout() { store.del(TOKEN_KEY); renderAuth(); const p = $("#picker"); if (p) p.hidden = true; }

// ---------------------------------------------------------------- 自分のログから選ぶ
// ログインに使うスコープ。view-user-profile があるとログイン中のユーザー（currentUser）が分かり、
// その人がアップロードしたログを一覧できる
const LOGIN_SCOPE = "view-user-profile";
const REPORTS_PER_PAGE = 20;
const picker = { userId: null, page: 0, hasMore: false, reports: [] };

const USER_Q = `{ userData { currentUser { id name } } }`;
const REPORTS_Q = `
query($u:Int!,$p:Int!,$n:Int!){ reportData{ reports(userID:$u,page:$p,limit:$n){
  data{ code title startTime zone{ name } } has_more_pages }}}`;
const FIGHTS_Q = `
query($code:String!){ reportData{ report(code:$code){
  fights(killType:Encounters){ id name kill fightPercentage startTime endTime } }}}`;

const fmtDate = (ms) => {
  const d = new Date(ms);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

async function loadPicker() {
  const box = $("#picker");
  const t = validToken();
  box.hidden = true;
  if (!t || t.api !== "user") return;  // 自分のログはログインしたときだけ
  if (t.scope !== LOGIN_SCOPE) {
    $("#auth").insertAdjacentHTML("beforeend",
      ` ／ 自分のログから選ぶには <button type="button" class="link" id="relogin">ログインし直す</button>`);
    $("#relogin").onclick = () => { logout(); login(null); };
    return;
  }
  try {
    const u = (await gql(USER_Q, {})).userData.currentUser;
    picker.userId = u.id; picker.page = 0; picker.reports = [];
    await loadMoreReports();
    box.hidden = false;
  } catch (e) {
    status(`自分のログの一覧を取れませんでした：${e.message}`, true);
  }
}

async function loadMoreReports() {
  picker.page += 1;
  const r = (await gql(REPORTS_Q, { u: picker.userId, p: picker.page, n: REPORTS_PER_PAGE })).reportData.reports;
  picker.reports.push(...r.data);
  picker.hasMore = r.has_more_pages;
  const sel = $("#reports");
  sel.innerHTML = `<option value="">自分がアップロードしたログから選ぶ（${picker.reports.length}件）</option>` +
    picker.reports.map((x) => `<option value="${esc(x.code)}">${esc(fmtDate(x.startTime))}　${esc(x.title)}` +
      `${x.zone ? `（${esc(x.zone.name)}）` : ""}</option>`).join("");
  $("#more").hidden = !picker.hasMore;
}

async function pickReport(code) {
  const fs = $("#fights");
  fs.hidden = true;
  if (!code) return;
  $("#url").value = `${SITE}/reports/${code}`;
  try {
    const fights = (await gql(FIGHTS_Q, { code })).reportData.report.fights;
    fs.innerHTML = `<option value="">全プル（${fights.length}）</option>` + fights.map((f) => {
      const res = f.kill ? "クリア" : `全滅${f.fightPercentage != null ? ` 残り${f.fightPercentage.toFixed(1)}%` : ""}`;
      return `<option value="${f.id}">#${f.id} ${esc(f.name)}　${res}（${mmss(f.endTime - f.startTime)}）</option>`;
    }).join("");
    fs.hidden = !fights.length;
  } catch (e) {
    status(`プルの一覧を取れませんでした：${e.message}`, true);
  }
}

function pickFight(id) {
  const code = $("#reports").value;
  if (code) $("#url").value = `${SITE}/reports/${code}` + (id ? `?fight=${id}` : "");
}

function renderAuth() {
  const t = validToken();
  $("#auth").innerHTML = t
    ? `FF Logs にログイン中 <button type="button" class="link" id="logout">ログアウト</button>`
    : `解析には FF Logs へのログインが必要です（初回のみ）`;
  const b = $("#logout");
  if (b) b.onclick = logout;
}

// ---------------------------------------------------------------- API
async function gql(query, variables) {
  const t = validToken();
  if (!t) throw Object.assign(new Error("ログインが必要です"), { needLogin: true });
  const r = await fetch(API_BASE + (t.api || "user"), {
    method: "POST",
    headers: { Authorization: `Bearer ${t.access_token}`, "Content-Type": "application/json" },
    body: JSON.stringify({ query, variables }),
  });
  if (r.status === 401) { store.del(TOKEN_KEY); throw Object.assign(new Error("ログインの有効期限が切れました"), { needLogin: true }); }
  if (!r.ok) throw new Error(`FF Logs API エラー ${r.status}`);
  const j = await r.json();
  if (j.errors) throw new Error(`FF Logs API エラー: ${j.errors[0].message}（非公開ログは解析できません）`);
  return j.data;
}

const REPORT_Q = `
query($code:String!){ reportData{ report(code:$code){
  title startTime
  fights(killType:Encounters){ id encounterID name startTime endTime kill
    fightPercentage lastPhase phaseTransitions{ id startTime } }
  phases{ encounterID phases{ id name } }
  masterData(translate:true){
    actors(type:"Player"){ id name subType server }
    npcs: actors(type:"NPC"){ id name gameID }
    abilities{ gameID name } }
}}}`;

const EVENTS_Q = `
query($code:String!,$f:[Int]!,$dt:EventDataType!,$h:HostilityType!,$s:Float!,$e:Float!){
 reportData{ report(code:$code){
  events(fightIDs:$f,dataType:$dt,hostilityType:$h,startTime:$s,endTime:$e,limit:10000,translate:true){
    data nextPageTimestamp }}}}`;

const POS_Q = `
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){
 reportData{ report(code:$code){
  events(fightIDs:$f,hostilityType:Friendlies,startTime:$s,endTime:$e,limit:10000,includeResources:true){
    data }}}}`;

// 立ち位置チェック用：プル全体のイベントを座標つきで取得
const ALL_EVENTS_Q = `
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){ reportData{ report(code:$code){
  events(fightIDs:$f,startTime:$s,endTime:$e,limit:10000,includeResources:true){ data nextPageTimestamp }}}}`;
async function fetchAllEvents(code, fight) {
  const out = [];
  let start = fight.startTime;
  while (start != null) {
    const ev = (await gql(ALL_EVENTS_Q, { code, f: [fight.id], s: start, e: fight.endTime })).reportData.report.events;
    out.push(...ev.data);
    start = ev.nextPageTimestamp;
  }
  return out;
}

// 野良主流の立ち位置テンプレート（strat_learn.py で作る）。無ければ立ち位置チェックはしない
const STRAT_MAP_MAX = 12;  // 立ち位置ずれのある瞬間を1プルに何か所まで出すか
const MOMENT_MS = 3000;    // 死亡の瞬間と、この時間以内の立ち位置の比較は同じ瞬間としてまとめる
const STRAT_CIRCLE_R = 1.0;
// 立ち位置図の背景に敷く床の画像（真上から見たもの）。matora さんの ff14sst の画像を直接読み込む
// （このリポジトリには入れない）。画像は 1440px 四方で、円の縁（713px）がフィールドの半径20ヤルム
const FLOOR_ENCOUNTER = 1079;  // 絶もうひとつの未来
const FLOOR_BASE = "https://matora.xyz/ff14sst/sst_contents/image/floor/ex_eden/";
const FLOOR_BY_PHASE = { 1: "E11s-Arena.png", 2: "E08s-Arena.png", 3: "E12s-P2-Arena.png", 4: "E12s-P2-Arena.png", 5: "E12s-P1-Arena.png" };
const FLOOR_HALF = 20 * 720 / 713;  // 画像の中心から端までの長さ（ヤルム）
function floorUrl(fight, t) {
  if (fight.encounterID !== FLOOR_ENCOUNTER) return null;
  let ph = 1;
  for (const x of fight.phaseTransitions || []) if (x.startTime <= t) ph = x.id;
  return FLOOR_BY_PHASE[ph] ? FLOOR_BASE + FLOOR_BY_PHASE[ph] : null;
}
// 立ち位置図の背景の床（フィールド中心 x=100, y=100 に合わせて敷く）
// フィールドマーカー（FF Logs にはマーカーの記録が無いので、いつもの配置を描く。fru_miss.py の WAYMARKS と同じ）
const WAYMARK_R = 9.5;  // P3 の砂時計と同じ円
const WAYMARKS = [["A", 0, "#e04848"], ["B", 90, "#e0c040"], ["C", 180, "#4890e0"], ["D", 270, "#a060e0"],
  ["1", 45, "#e04848"], ["2", 135, "#e0c040"], ["3", 225, "#4890e0"], ["4", 315, "#a060e0"]];
function waymarkSvg(X, Y, k) {
  return WAYMARKS.map(([name, deg, col]) => {
    const x = 100 + WAYMARK_R * Math.sin(deg * Math.PI / 180), y = 100 - WAYMARK_R * Math.cos(deg * Math.PI / 180);
    const r = 1.1 * k, cx = Number(X(x)), cy = Number(Y(y));
    const shape = /[A-D]/.test(name) ? `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${r.toFixed(1)}"`
      : `<rect x="${(cx - r).toFixed(1)}" y="${(cy - r).toFixed(1)}" width="${(2 * r).toFixed(1)}" height="${(2 * r).toFixed(1)}"`;
    return `${shape} fill="${col}" fill-opacity=".25" stroke="${col}" stroke-width="1.5"/>` +
      `<text x="${cx.toFixed(1)}" y="${(cy + 4.5).toFixed(1)}" text-anchor="middle" font-size="13" font-weight="700" fill="#fff">${name}</text>`;
  }).join("");
}

function floorSvg(url, X, Y, k) {
  if (!url) return "";
  return `<image href="${esc(url)}" x="${X(100 - FLOOR_HALF)}" y="${Y(100 - FLOOR_HALF)}" ` +
    `width="${(2 * FLOOR_HALF * k).toFixed(1)}" height="${(2 * FLOOR_HALF * k).toFixed(1)}" opacity=".8" preserveAspectRatio="none"/>`;
}  // 立ち位置図の点線の〇（野良主流の担当位置）の半径（ヤルム。全員同じ大きさ）
let stratTemplates;
async function loadStrat() {
  if (stratTemplates === undefined) {
    try {
      const r = await fetch(`strat_templates.json?v=${encodeURIComponent(window.APP_VERSION || "")}`, { cache: "no-cache" });
      stratTemplates = r.ok ? await r.json() : null;
    } catch { stratTemplates = null; }
  }
  return stratTemplates;
}

// ---------------------------------------------------------------- 火力（野良クリアの rDPS の中央値との比較。fru_miss.py の check_dps）
const DPS_WARN = 0.9, DPS_BAD = 0.8;
let dpsMedians;
async function loadDps() {
  if (dpsMedians === undefined) {
    try {
      const r = await fetch(`dps_medians.json?v=${encodeURIComponent(window.APP_VERSION || "")}`, { cache: "no-cache" });
      dpsMedians = r.ok ? await r.json() : null;
    } catch { dpsMedians = null; }
  }
  return dpsMedians;
}
const DPS_TABLE_Q = `
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){ reportData{ report(code:$code){
  table(fightIDs:$f,dataType:DamageDone,startTime:$s,endTime:$e) }}}`;
// [[フェーズid, 開始, 終了]]。終了は次のフェーズの開始（最後はプルの終わり）
function phaseWindows(f) {
  const tr = [...(f.phaseTransitions || [])].sort((a, b) => a.startTime - b.startTime);
  if (!tr.length) return [[1, f.startTime, f.endTime]];
  return tr.map((x, i) => [x.id, x.startTime, i + 1 < tr.length ? tr[i + 1].startTime : f.endTime]).filter(([, s, e]) => e > s);
}
async function rdpsTable(code, fid, s, e) {
  const d = (await gql(DPS_TABLE_Q, { code, f: [fid], s, e })).reportData.report.table.data;
  // FF Logs と同じく、ボスに攻撃できない時間（damageDowntime）を除いた時間で割る
  const sec = Math.max(1, ((d.totalTime || (e - s)) - (d.damageDowntime || 0)) / 1000);
  return (d.entries || []).filter((x) => x.type !== "LimitBreak" && x.type !== "Pet")
    .map((x) => [x.name, x.type, (x.totalRDPS ?? x.total ?? 0) / sec]);
}
// フェーズの開始から sec 秒までの rDPS の中央値（30秒ごとの値を直線でつなぐ）
function medianAt(m, sec) {
  const pts = (m.curve || []).filter(([, , n]) => n >= 3);
  if (!pts.length) return m.median;
  if (sec <= pts[0][0]) return pts[0][1];
  for (let i = 1; i < pts.length; i++) {
    const [k0, v0] = pts[i - 1], [k1, v1] = pts[i];
    if (sec <= k1) return v0 + (v1 - v0) * (sec - k0) / (k1 - k0);
  }
  return pts[pts.length - 1][1];
}
async function checkDps(code, f, dps, deaths, phaseName) {
  const wins = phaseWindows(f);
  if (wins.length) {
    // 最後のフェーズは、そのフェーズで最初に誰かが倒れた時点まで（全滅後の時間で薄まらないように）
    const [ph, s, e] = wins[wins.length - 1];
    const first = Math.min(e, ...deaths.filter((d) => s <= d.ts && d.ts < e).map((d) => d.ts));
    if (first - s >= 5000) wins[wins.length - 1] = [ph, s, first];
  }
  const out = [];
  for (let k = 0; k < wins.length; k++) {
    const [ph, s, e] = wins[k];
    const med = ((dps.phases || {})[String(ph)] || {}).jobs || {};
    const partial = k === wins.length - 1;
    const rows = (await rdpsTable(code, f.id, s, e)).map(([name, jb, v]) => {
      const m = med[jb];
      const ref = m ? (partial ? medianAt(m, (e - s) / 1000) : m.median) : null;
      return { name, job: jb, rdps: v, median: ref, n: m ? m.n : 0, ratio: ref ? v / ref : null,
        died: deaths.some((d) => d.name === name && s <= d.ts && d.ts <= e) };
    });
    out.push({ phase: phaseName(ph), partial, sec: (e - s) / 1000, rows });
  }
  return out;
}
function renderDps(dps) {
  const names = [];
  for (const w of dps) for (const r of w.rows) if (!names.some(([n]) => n === r.name)) names.push([r.name, r.job]);
  const h = [`<h4>火力（野良クリアの中央値との比較）</h4><p class="sub">フェーズごとの rDPS と、野良クリアの同じジョブ・同じフェーズの rDPS の中央値の比。` +
    `最後のフェーズは、そのフェーズで最初に誰かが倒れた時点までの値で、野良クリアの同じ秒数までの中央値と比べる。† はそのフェーズで倒れた人。</p>`,
    `<div class="scroll"><table><thead><tr><th>プレイヤー</th><th>ジョブ</th>`];
  for (const w of dps) h.push(`<th>${esc(w.phase.split(":")[0])}${w.partial ? `（開始から${w.sec.toFixed(0)}秒）` : ""}</th>`);
  h.push("</tr></thead><tbody>");
  const fmt = (v) => Math.round(v).toLocaleString("en-US");
  for (const [name, jb] of names) {
    h.push(`<tr><td>${esc(name)}</td><td>${esc(job(jb))}</td>`);
    for (const w of dps) {
      const r = w.rows.find((x) => x.name === name);
      if (!r) { h.push(`<td class="muted">-</td>`); continue; }
      if (r.ratio == null) { h.push(`<td class="n muted">${fmt(r.rdps)}（比較なし）</td>`); continue; }
      const cls = r.ratio < DPS_BAD ? "bad" : r.ratio < DPS_WARN ? "warn" : "";
      h.push(`<td class="n ${cls}">${fmt(r.rdps)}（${(r.ratio * 100).toFixed(0)}%）${r.died ? "†" : ""}</td>`);
    }
    h.push("</tr>");
  }
  h.push("</tbody></table></div>");
  return h.join("");
}

// snaps（死亡の瞬間の立ち位置図）には、近くに学習済みのギミックがあれば担当位置（expected）を付ける
async function checkStrat(code, f, tm, players, npcs, abil, phaseAt, snaps = []) {
  const real = new Map([...players].filter(([, a]) => a.subType !== "LimitBreak" && a.subType !== "Unknown"));
  const events = await fetchAllEvents(code, f);
  const run = StratPos.makeRun(events, real, npcs, f.startTime);
  // テンプレートとの比較に、ギミック別の判定（シンソイルセヴァー）を加えて時刻順に並べる
  // 立ち位置ずれは、死亡が発生したギミックだけを見る
  // 頭割りの判定が出た瞬間は、テンプレートとの比較を外す
  const stack = StratPos.stackCheck(events, run).filter((r) => StratPos.deathNear(run, r.t));
  const checks = [...StratPos.dropOverlaps(StratPos.checkRun(tm, run, true), stack), ...stack, ...[...StratPos.fofCheck(events, run), ...StratPos.apocCheck(events, run), ...StratPos.towerCheck(events, run)].filter((r) => StratPos.deathNear(run, r.t))]
    .sort((a, b) => a.t - b.t);
  for (const s of snaps) {
    const e = StratPos.expectedAt(tm, run, s.t);
    s.expected = e ? new Map([...e].map(([p, v]) => [String(p), v])) : null;
  }
  const rows = [];
  for (const r of checks) {
    r.mech = r.mechLabel || `${abil.get(r.cp.ability) || r.cp.name}#${r.cp.occurrence}`;
    r.time = mmss(r.t - f.startTime);
    for (const fl of r.flags) {
      rows.push({ pid: fl.pid, name: players.get(fl.pid).name, time: r.time, t: r.t, phase: phaseAt(f, r.t), mech: r.mech,
        kind: fl.kind, dev: fl.dev, lim: fl.lim, slotRole: fl.slotRole, type: r.type,
        msg: fl.msg ? fl.msg + (fl.swap != null && players.has(fl.swap) ? `（${players.get(fl.swap).name}と場所が入れ替わっていた）` : "") : fl.msg });
    }
  }
  const groups = checks.filter((r) => r.groupFlags.length).map((r) => ({ time: r.time, t: r.t, phase: phaseAt(f, r.t), mech: r.mech,
    n: r.groupFlags.length, role: r.groupFlags.filter((x) => x.kind === "role").length,
    debuff: r.groupFlags.filter((x) => x.kind === "debuff").length }));
  return { checked: checks.length, rows, groups, snaps: checks.filter((r) => r.flags.length).slice(0, STRAT_MAP_MAX),
    mechs: mechTable(events, run, abil, f) };
}

// 時間圧縮・アポカリプス・竜詩・時間結晶で、誰にどのデバフが付いたか（fru_miss.py の mech_table）
const ROLE8_ORDER = ["MT", "ST", "H1", "H2", "D1", "D2", "D3", "D4"];
function mechLabel(abil, key, sec) {
  const name = (abil.get(key) || String(key)).replace("ディレイスペル：", "");
  return sec ? `${name}（${sec}秒）` : name;
}
function mechTable(events, run, abil, f) {
  const P = new Map([...run.players].filter(([p]) => (run.tracks.get(p) || []).length));
  const roles = StratPos.openingRoles(run, P) || new Map();
  const ord = (r) => (ROLE8_ORDER.includes(r) ? ROLE8_ORDER.indexOf(r) : 99);
  return StratPos.mechDebuffs(events, run).map((m) => ({
    name: m.name, time: mmss(m.t - f.startTime),
    rows: [...new Set([...m.rows.keys(), ...[...P.keys()].filter((p) => !run.deaths.has(p) || run.deaths.get(p) > m.t)])]
      .map((pid) => { const v = [...new Set((m.rows.get(pid) || []).map(([, k, s]) => mechLabel(abil, k, s)))]; const sg = m.signs.get(pid); return { pid, role: roles.get(pid) || "", items: v.length ? v : ["なし"], sign: sg ? (StratPos.SIGN_NAMES[sg] || String(sg)) : "" }; })
      .sort((a, b) => ord(a.role) - ord(b.role) || a.pid - b.pid),
  }));
}
function renderMechs(mechs, players) {
  const h = [`<h4>デバフ・目印</h4><p class="sub">各ギミックの開始時に付いたデバフ（秒数）と、開始から15秒以内に付いた目印（攻撃1 など）。ロールは P1 開幕の散開から決めたもの。</p>`];
  for (const m of mechs) {
    h.push(`<p class="sub"><b>${esc(m.name)}（${m.time}）</b></p><div class="scroll"><table><thead><tr><th>ロール</th><th>プレイヤー</th><th>目印</th><th>デバフ</th></tr></thead><tbody>`);
    for (const r of m.rows) {
      const a = players.get(r.pid);
      h.push(`<tr><td>${esc(r.role)}</td><td>${esc(a.name)}（${esc(job(a.subType))}）</td><td>${esc(r.sign)}</td><td>${esc(r.items.join("、"))}</td></tr>`);
    }
    h.push("</tbody></table></div>");
  }
  return h.join("");
}

async function fetchEvents(code, fight, dataType) {
  const out = [];
  let start = fight.startTime;
  while (start != null) {
    const d = await gql(EVENTS_Q, { code, f: [fight.id], dt: dataType, h: "Friendlies", s: start, e: fight.endTime });
    const ev = d.reportData.report.events;
    out.push(...ev.data);
    start = ev.nextPageTimestamp;
  }
  return out;
}

// 座標のキー：プレイヤーは actorID、敵は "actorID:instance"（鏡などは同じIDに複数個体がいる）
async function fetchPositions(code, fight, tEnd, players) {
  const d = await gql(POS_Q, { code, f: [fight.id], s: tEnd - POS_TRAIL_MS, e: tEnd + POS_AFTER_MS + 1 });
  const key = (e, side) => {
    const id = e[side + "ID"];
    return players.has(id) ? String(id) : `${id}:${e[side + "Instance"] || 1}`;
  };
  const pos = new Map();
  const attacked = new Map();
  for (const e of d.reportData.report.events.data) {
    if (e.type === "damage" && players.has(e.sourceID) && !players.has(e.targetID)) {
      const k = key(e, "target");
      attacked.set(k, (attacked.get(k) || 0) + 1);
    }
    for (const side of ["source", "target"]) {
      const r = e[side + "Resources"], id = e[side + "ID"];
      if (r && "x" in r && id != null && id >= 0) {
        const k = key(e, side);
        if (!pos.has(k)) pos.set(k, []);
        pos.get(k).push([e.timestamp, r.x / 100, r.y / 100]);
      }
    }
  }
  // 座標はイベントがあったときしか記録されないので、直前の記録が古ければ直後の記録を最後に足す（図はリストの最後の座標を使う）
  for (const [k, v] of [...pos]) {
    v.sort((a, b) => a[0] - b[0]);
    const pre = v.filter((s) => s[0] <= tEnd), post = v.filter((s) => s[0] > tEnd);
    if (post.length && (!pre.length || tEnd - pre[pre.length - 1][0] > post[0][0] - tEnd)) pre.push(post[0]);
    if (pre.length) pos.set(k, pre); else pos.delete(k);
  }
  return { pos, attacked };
}

function parseUrl(text) {
  text = text.trim();
  const m = text.match(/reports\/([A-Za-z0-9]{16})/) || text.match(/^([A-Za-z0-9]{16})$/);
  if (!m) throw new Error("FF Logs のレポートURLが読み取れませんでした");
  const f = text.match(/fight=(\d+|last)/);
  return { code: m[1], fightSel: f ? f[1] : null };
}

// ---------------------------------------------------------------- 解析
async function analyze(code, fightSel) {
  status("レポート情報を取得中…");
  const rep = (await gql(REPORT_Q, { code })).reportData.report;
  if (!rep) throw new Error("レポートが見つかりません（URL違い or 非公開）");
  let fights = rep.fights;
  if (!fights.length) throw new Error("このレポートにボス戦が見つかりません");
  if (fightSel === "last") fights = [fights[fights.length - 1]];
  else if (fightSel) {
    fights = fights.filter((f) => f.id === Number(fightSel));
    if (!fights.length) throw new Error(`fight=${fightSel} が見つかりません`);
  }
  const players = new Map(rep.masterData.actors.map((a) => [a.id, a]));
  const npcs = new Map((rep.masterData.npcs || []).map((a) => [a.id, a]));
  const abil = new Map(rep.masterData.abilities.map((a) => [a.gameID, a.name]));
  const phaseNames = {};
  for (const p of rep.phases || []) phaseNames[p.encounterID] = Object.fromEntries(p.phases.map((ph) => [ph.id, ph.name]));
  const pname = (id) => (players.get(id) || {}).name || `#${id}`;
  const phaseAt = (f, ts) => {
    let cur = null;
    for (const t of f.phaseTransitions || []) if (t.startTime <= ts) cur = t.id;
    return cur == null ? "" : ((phaseNames[f.encounterID] || {})[cur] || `P${cur}`);
  };

  const pulls = [];
  for (const [i, f] of fights.entries()) {
    status(`プル #${f.id} を解析中…（${i + 1}/${fights.length}）`);
    const [deathEv, dmgEv, debuffEv] = await Promise.all([
      fetchEvents(code, f, "Deaths"), fetchEvents(code, f, "DamageTaken"), fetchEvents(code, f, "Debuffs")]);
    const deaths = deathEv.filter((e) => e.type === "death" && players.has(e.targetID)).sort((a, b) => a.timestamp - b.timestamp);
    const dmg = dmgEv.filter((e) => e.type === "damage" && players.has(e.targetID));
    const debuffs = debuffEv.filter((e) => (e.type === "applydebuff" || e.type === "applydebuffstack") && players.has(e.targetID));
    const hitsBy = new Map();
    for (const e of dmg) { if (!hitsBy.has(e.targetID)) hitsBy.set(e.targetID, []); hitsBy.get(e.targetID).push(e); }

    const deathRows = deaths.map((d, n) => {
      const ts = d.timestamp;
      const prior = (hitsBy.get(d.targetID) || []).filter((h) => ts - 10000 <= h.timestamp && h.timestamp <= ts);
      const lastHits = prior.slice(-3);
      let kid = d.killingAbilityGameID || d.abilityGameID;
      if (!kid && lastHits.length) kid = lastHits[lastHits.length - 1].abilityGameID;
      const killer = kid ? (abil.get(kid) || "不明") : "不明（デバフ/即死など）";
      const kh = prior.filter((h) => h.abilityGameID === kid);
      const k0 = kh[kh.length - 1];
      return {
        n: n + 1, pid: d.targetID, name: pname(d.targetID), ts,
        killTs: k0 ? k0.timestamp : ts, killId: kid,
        killSrc: k0 && k0.sourceID != null ? `${k0.sourceID}:${k0.sourceInstance || 1}` : null,
        time: mmss(ts - f.startTime), phase: phaseAt(f, ts), ability: killer,
        wipeTail: !f.kill && f.endTime - ts <= WIPE_TAIL_MS, mass: 0, baitedBy: null,
        hits: lastHits.map((h) => ({
          ability: abil.get(h.abilityGameID) || "?", amount: (h.amount || 0) + (h.absorbed || 0),
          overkill: h.overkill || 0, time: mmss(h.timestamp - f.startTime),
        })),
      };
    });
    markMassDeaths(deathRows);

    const debuffRows = [];
    for (const e of debuffs.sort((a, b) => a.timestamp - b.timestamp)) {
      const nm = abil.get(e.abilityGameID) || "";
      if (!(nm in MISTAKE_DEBUFFS)) continue;
      const cause = (hitsBy.get(e.targetID) || []).filter((h) => e.timestamp - h.timestamp >= 0 && e.timestamp - h.timestamp <= 1000);
      debuffRows.push({
        pid: e.targetID, name: pname(e.targetID), kind: MISTAKE_DEBUFFS[nm], debuff: nm,
        time: mmss(e.timestamp - f.startTime), phase: phaseAt(f, e.timestamp),
        cause: cause.length ? (abil.get(cause[cause.length - 1].abilityGameID) || "?") : "?",
      });
    }

    const snaps = await buildSnapshots(code, f, deathRows, players, npcs);
    const tm = await loadStrat();
    let strat = null;
    if (tm && tm.encounterID === f.encounterID) {
      status(`プル #${f.id} の立ち位置を野良主流と比較中…（${i + 1}/${fights.length}）`);
      strat = await checkStrat(code, f, tm, players, npcs, abil, phaseAt, snaps);
    }
    for (const s of [...snaps, ...((strat && strat.snaps) || [])]) s.floor = floorUrl(f, s.t);
    const dm = await loadDps();
    let dps = null;
    if (dm && !f.kill && dm.encounterID === f.encounterID) {
      status(`プル #${f.id} の火力を野良クリアと比較中…（${i + 1}/${fights.length}）`);
      dps = await checkDps(code, f, dm, deathRows, (ph) => (phaseNames[f.encounterID] || {})[ph] || `P${ph}`);
    }
    pulls.push({
      id: f.id, kill: f.kill, percent: f.fightPercentage, duration: mmss(f.endTime - f.startTime),
      lastPhase: (phaseNames[f.encounterID] || {})[f.lastPhase] || "",
      deaths: deathRows, debuffs: debuffRows, snaps, strat, dps,
      link: `${SITE}/reports/${code}?fight=${f.id}&type=deaths`,
    });
  }
  return { rep, players, pulls };
}

// 同じ死因で短時間に複数人が死んだ死亡は「巻き込み」（原因は別の人のことが多い）
function markMassDeaths(rows) {
  const real = rows.filter((d) => !d.wipeTail && !d.ability.startsWith("不明"));
  for (const d of real) {
    const g = real.filter((x) => x.ability === d.ability && Math.abs(x.ts - d.ts) <= MASS_DEATH_MS);
    if (g.length >= MASS_DEATH_MIN) d.mass = g.length;
  }
}

// 立ち位置図を作る場面：巻き込み死（同時多数死）、誘導ビームでの死亡、巻き込みでない最初の死亡。
// 誘導ビームの誘導者が見つかった死亡には baitedBy（誘導者の pid）を付ける。
async function buildSnapshots(code, fight, rows, players, npcs) {
  const real = rows.filter((d) => !d.wipeTail);
  const moments = [];
  for (const d of real) {
    if (moments.some((m) => m.kid === d.killId && Math.abs(d.killTs - m.t) <= MASS_DEATH_MS)) continue;
    let g;
    if (d.mass) g = real.filter((x) => x.killId === d.killId && Math.abs(x.killTs - d.killTs) <= MASS_DEATH_MS);
    else if (!moments.length || BEAM_ABILITY_IDS.has(d.killId)) g = [d];
    else continue;
    moments.push({ t: Math.max(...g.map((x) => x.killTs)), kid: d.killId, name: d.ability, rows: g,
      dead: new Set(g.map((x) => String(x.pid))) });
  }
  const snaps = [];
  for (const m of moments) {
    const { pos, attacked } = await fetchPositions(code, fight, m.t, players);
    const visibleNpc = (k) => {
      if (!k.includes(":")) return false;
      const a = npcs.get(Number(k.split(":")[0]));
      return a && (a.gameID || 0) < HELPER_GAME_ID;
    };
    const boss = [...attacked.entries()].sort((a, b) => b[1] - a[1]).map(([k]) => k)
      .find((k) => pos.has(k) && visibleNpc(k)) || null;
    const enemies = [...pos.keys()].filter((k) => visibleNpc(k) &&
      (k === boss || MAP_NPC_NAMES.has(npcs.get(Number(k.split(":")[0])).name)))
      .map((k) => ({ key: k, name: k === boss ? "ボス" : npcs.get(Number(k.split(":")[0])).name, boss: k === boss }));
    let baiter = null;
    if (BEAM_ABILITY_IDS.has(m.kid)) {
      const gone = new Set(rows.filter((x) => x.ts < m.t).map((x) => String(x.pid)));  // この時点で既に死んでいた人
      baiter = findBeamBaiter(pos, new Map(m.rows.map((x) => [String(x.pid), x.killSrc])),
        [...players.keys()].map(String).filter((k) => !gone.has(k)));
      if (baiter) for (const x of m.rows) x.baitedBy = Number(baiter.pid);
    } else if (m.dead.size >= MASS_DEATH_MIN) {
      baiter = findBaiter(pos, enemies.filter((e) => !e.boss).map((e) => e.key), m.dead, players);
    }
    snaps.push({
      t: m.t, time: mmss(m.t - fight.startTime), ability: m.name, dead: m.dead, pos,
      players: [...players.keys()].map(String).filter((k) => pos.has(k)),
      enemies, baiter,
    });
  }
  return snaps;
}

const bearing = (s, d) => ((Math.atan2(d[0] - s[0], -(d[1] - s[1])) * 180 / Math.PI) + 360) % 360;
const angleDiff = (a, b) => Math.abs(((a - b + 540) % 360) - 180);
const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

// 鏡の扇は「鏡→対象者」を結んだ方向に出る。鏡の近くにいて、その延長線上に死者が並ぶ人を探す
function findBaiter(pos, mirrors, dead, players) {
  const last = (k) => pos.get(k)[pos.get(k).length - 1].slice(1);
  const victims = [...dead].filter((k) => pos.has(k)).map(last);
  if (!victims.length) return null;
  let best = null;
  for (const m of mirrors) {
    const mp = last(m);
    for (const id of players.keys()) {
      const k = String(id);
      if (dead.has(k) || !pos.has(k)) continue;
      const pp = last(k);
      const dd = dist(mp, pp);
      if (dd > BAIT_MAX_DIST || victims.some((v) => dist(mp, v) < dd)) continue;
      const b = bearing(mp, pp);
      const dev = Math.max(...victims.map((v) => angleDiff(b, bearing(mp, v))));
      if (dev <= BAIT_ANGLE_TOL && (!best || dev < best.dev)) best = { pid: k, src: m, dev, kind: "fan" };
    }
  }
  return best;
}

// 誘導ビーム：発生源に一番近い生存者に向けてビームが出る。死者がその延長線上にいれば一番近い人を誘導者とみなす。
// 一番近い人も死んでいる場合（本来の誘導者が不在など）は null。
// victims: Map(死者pid → 致命打の発生源キー)、alive: 致命打の時点で生きていた pid
function findBeamBaiter(pos, victims, alive) {
  const last = (k) => pos.get(k)[pos.get(k).length - 1].slice(1);
  const bySrc = new Map();
  for (const [pid, src] of victims) {
    if (!src || !pos.has(src) || !pos.has(pid)) continue;
    if (!bySrc.has(src)) bySrc.set(src, []);
    bySrc.get(src).push(last(pid));
  }
  let best = null;
  for (const [src, vs] of bySrc) {
    const sp = last(src);
    const cands = alive.filter((k) => pos.has(k));
    if (!cands.length) continue;
    const near = cands.reduce((a, b) => (dist(sp, last(b)) < dist(sp, last(a)) ? b : a));
    if (victims.has(near)) continue;
    const bp = last(near), n = dist(sp, bp);
    if (n < 0.1) continue;
    const ux = (bp[0] - sp[0]) / n, uy = (bp[1] - sp[1]) / n;
    const off = Math.max(...vs.map(([vx, vy]) => {
      const along = (vx - sp[0]) * ux + (vy - sp[1]) * uy;
      return along >= n ? Math.abs((vx - sp[0]) * uy - (vy - sp[1]) * ux) : Infinity;
    }));
    if (off <= BEAM_HALF_WIDTH && (!best || off < best.off)) best = { pid: near, src, off, kind: "beam" };
  }
  return best;
}

// ---------------------------------------------------------------- 描画
const roleColor = (sub) => TANKS.has(sub) ? "var(--tank)" : HEALERS.has(sub) ? "var(--healer)" : "var(--dps)";

// checks（同じ瞬間の立ち位置の比較）があれば、その担当位置（点線の〇）とずれた人（黄色の輪・線）を重ねる
function renderSnapshot(snap, players, checks = []) {
  const pos = snap.pos;
  const last = (k) => pos.get(k)[pos.get(k).length - 1];
  const shown = [...snap.players, ...snap.enemies.map((e) => e.key)];
  if (!shown.length) return "<p class='sub'>座標データがありません</p>";
  const cx = 100, cy = 100;  // 絶・零式のフィールド中心
  let exp = snap.expected || new Map();  // 野良主流の担当位置（クリアログの中央値）
  const flagged = new Set(checks.flatMap((c) => c.flags.map((f) => String(f.pid))));
  if (checks.length) {
    exp = new Map();
    for (const c of [...checks].sort((a, b) => b.flags.length - a.flags.length)) {  // ずれた人の担当位置は、ずれが出た比較のもの
      c.pids.forEach((p, i) => {
        const k = String(p);
        if (!exp.has(k) || (flagged.has(k) && c.flags.some((f) => String(f.pid) === k))) exp.set(k, c.expected[i]);
      });
    }
  }
  const extra = checks.flatMap((c) => Object.values(c.anchors || {}).flat());
  const half = Math.max(20, ...shown.map((k) => Math.max(Math.abs(last(k)[1] - cx), Math.abs(last(k)[2] - cy)) + 3),
    ...[...exp.values()].map(([x, y]) => Math.max(Math.abs(x - cx), Math.abs(y - cy)) + STRAT_CIRCLE_R + 1));
  const W = 460, k = W / (2 * half);
  const X = (x) => ((x - cx + half) * k).toFixed(1), Y = (y) => ((y - cy + half) * k).toFixed(1);
  const g = [`<svg viewBox="0 0 ${W} ${W}" class="map" role="img" aria-label="${esc(snap.time)} ${esc(snap.ability)} 時点の立ち位置">`,
    `<rect width="${W}" height="${W}" fill="var(--map-bg)"/>`,
    floorSvg(snap.floor, X, Y, k), waymarkSvg(X, Y, k),
    `<circle cx="${X(cx)}" cy="${Y(cy)}" r="${(20 * k).toFixed(1)}" fill="none" stroke="var(--map-line)"/>`,
    `<line x1="${X(cx)}" y1="0" x2="${X(cx)}" y2="${W}" stroke="var(--map-grid)"/>`,
    `<line x1="0" y1="${Y(cy)}" x2="${W}" y2="${Y(cy)}" stroke="var(--map-grid)"/>`,
    `<text x="${(+X(cx) + 4).toFixed(1)}" y="14" fill="var(--muted)" font-size="12">N</text>`];
  for (const e of snap.enemies) {
    const [, x, y] = last(e.key);
    const [col, sz] = e.boss ? ["var(--boss)", 14] : ["var(--mirror)", 10];
    g.push(`<rect x="${(+X(x) - sz / 2).toFixed(1)}" y="${(+Y(y) - sz / 2).toFixed(1)}" width="${sz}" height="${sz}" ` +
      `transform="rotate(45 ${X(x)} ${Y(y)})" fill="${col}"><title>${esc(e.name)}</title></rect>`);
  }
  for (const [x, y] of extra) {
    g.push(`<rect x="${(+X(x) - 5).toFixed(1)}" y="${(+Y(y) - 5).toFixed(1)}" width="10" height="10" transform="rotate(45 ${X(x)} ${Y(y)})" fill="var(--mirror)" opacity=".8"/>`);
  }
  for (const [pid, [ex, ey]] of exp) {
    if (!players.has(Number(pid))) continue;
    g.push(`<circle cx="${X(ex)}" cy="${Y(ey)}" r="${(STRAT_CIRCLE_R * k).toFixed(1)}" fill="none" stroke="#fff" stroke-width="1.5" stroke-dasharray="3 3" opacity="${flagged.has(pid) ? 1 : 0.55}">` +
      `<title>${esc(players.get(Number(pid)).name)} の担当位置（野良主流）</title></circle>`);
  }
  for (const pid of flagged) {
    if (!pos.has(pid) || !exp.has(pid)) continue;
    const [, x, y] = last(pid), [ex, ey] = exp.get(pid);
    g.push(`<line x1="${X(x)}" y1="${Y(y)}" x2="${X(ex)}" y2="${Y(ey)}" stroke="var(--bait)" stroke-width="1.5"/>`);
  }
  const bt = snap.baiter;
  for (const pid of snap.players) {
    const a = players.get(Number(pid)), [, x, y] = last(pid), dead = snap.dead.has(pid), j = job(a.subType);
    g.push(`<g><title>${esc(a.name)}（${esc(j)}）${dead ? "・死亡" : ""} x=${x.toFixed(1)} y=${y.toFixed(1)}</title>` +
      (flagged.has(pid) ? `<circle cx="${X(x)}" cy="${Y(y)}" r="${dead ? 17 : 13.5}" fill="none" stroke="var(--bait)" stroke-width="2.5"/>` : "") +
      (dead ? `<circle cx="${X(x)}" cy="${Y(y)}" r="13.5" fill="none" stroke="var(--dead)" stroke-width="2.5"/>` : "") +
      `<circle cx="${X(x)}" cy="${Y(y)}" r="10" fill="${roleColor(a.subType)}" stroke="var(--map-bg)" stroke-width="1.5"/>` +
      `<text x="${X(x)}" y="${(+Y(y) + 4.5).toFixed(1)}" text-anchor="middle" fill="#fff" font-size="12" font-weight="700">${esc(j.slice(0, 1))}</text></g>`);
  }
  g.push("</svg>");
  let btTxt = "";
  if (bt) {
    const a = players.get(Number(bt.pid));
    const why = bt.kind === "fan" ? `鏡→本人の延長線から死者が最大${Math.round(bt.dev)}°以内`
      : `ビームの発生源に一番近く、その延長線上（最大${bt.off.toFixed(1)}ヤルムのずれ）に死者`;
    btTxt = ` ／ 誘導者の可能性：<b class="bad">${esc(a.name)}（${esc(job(a.subType))}）</b>` +
      `<span class="muted">（${why}）</span>`;
  }
  const mechs = checks.filter((c) => c.mech !== snap.ability).map((c) => ` ／ ${esc(c.mech)}`).join("");
  return `<h4>${esc(snap.time)} ${esc(snap.ability)}${mechs}</h4><div class="snap"><div>この瞬間の立ち位置${btTxt}</div>${g.join("")}` +
    `<p class="sub">● 青=タンク 緑=ヒーラー 赤=DPS（文字はジョブの頭文字）／ 赤い輪=この攻撃で死亡 ／ ` +
    (flagged.size ? "黄色の輪=立ち位置のずれ（黄線で担当位置とつなぐ）／ " : "") +
    `◆紫=ボス ◆水色=鏡・砂時計など ／ ` +
    (exp.size ? "点線の〇=野良主流の担当位置（クリアした人の中央値）／ " : "") +
    "上が北。点に触れると名前と座標</p></div>";
}

// 死亡の瞬間（立ち位置図）と、近い時刻の立ち位置の比較を1つの「瞬間」にまとめる（fru_miss.py の build_moments）
function buildMoments(p) {
  const st = p.strat || {};
  const moments = (p.snaps || []).map((sn) => ({ t: sn.t, snap: sn, checks: [], deaths: [], rows: [], groups: [] }));
  for (const c of st.snaps || []) {
    const near = moments.filter((m) => m.snap && Math.abs(m.t - c.t) <= MOMENT_MS);
    if (near.length) near.reduce((a, m) => (Math.abs(m.t - c.t) < Math.abs(a.t - c.t) ? m : a)).checks.push(c);
    else moments.push({ t: c.t, snap: null, checks: [c], deaths: [], rows: [], groups: [] });
  }
  moments.sort((a, b) => a.t - b.t);
  for (const r of st.rows || []) {
    const m = moments.find((m) => m.checks.some((c) => c.t === r.t));
    if (m) m.rows.push(r);
  }
  for (const g of st.groups || []) {
    const m = moments.length ? moments.reduce((a, m) => (Math.abs(m.t - g.t) < Math.abs(a.t - g.t) ? m : a)) : null;
    if (m && Math.abs(m.t - g.t) <= MOMENT_MS) m.groups.push(g);
    else moments.push({ t: g.t, snap: null, checks: [], deaths: [], rows: [], groups: [g] });
  }
  moments.sort((a, b) => a.t - b.t);
  const rest = [];
  for (const d of p.deaths) {
    // 図に描いた死亡はその瞬間に。そうでなければ、致命打が一番近い瞬間（MOMENT_MS 以内）に入れる（全滅時の死亡も）
    let m = moments.find((m) => m.snap && m.snap.dead.has(String(d.pid)) && Math.abs(m.t - d.killTs) <= MOMENT_MS) || null;
    if (!m) {
      const near = moments.filter((m) => Math.abs(d.killTs - m.t) <= MOMENT_MS);
      m = near.length ? near.reduce((a, x) => (Math.abs(d.killTs - x.t) < Math.abs(d.killTs - a.t) ? x : a)) : null;
    }
    (m ? m.deaths : rest).push(d);
  }
  return { moments, rest };
}
const deathTag = (d, players) => (d.wipeTail ? `<span class="tag">全滅時</span>` : d.mass ? `<span class="tag">巻き込み（${d.mass}人同時）</span>`
  : d.baitedBy ? `<span class="tag">誘導ビームの巻き込み（誘導：${esc(players.get(d.baitedBy).name)}）</span>` : "");
const deathHits = (d) => d.hits.map((x) => `${esc(x.time)} ${esc(x.ability)} ${fmt(x.amount)}` +
  (x.overkill ? ` <span class="bad">(超過${fmt(x.overkill)})</span>` : "")).join("<br>") || `<span class="muted">なし</span>`;
function renderDeaths(deaths, players) {
  const h = [`<div class="scroll"><table><thead><tr><th>#</th><th>時間</th><th>フェーズ</th><th>死亡者</th><th>死因</th><th>直前の被弾（最大3件）</th></tr></thead><tbody>`];
  for (const d of deaths) {
    h.push(`<tr class="${d.wipeTail ? "muted" : ""}"><td class="n">${d.n}</td><td>${d.time}</td><td>${esc(d.phase)}</td>` +
      `<td>${esc(d.name)}${deathTag(d, players)}</td><td>${esc(d.ability)}</td><td>${deathHits(d)}</td></tr>`);
  }
  h.push("</tbody></table></div>");
  return h.join("");
}
const stratWhat = (r) => (r.msg ? esc(r.msg)
  : r.kind === "pos" ? `担当位置から ${r.dev.toFixed(1)} ヤルム（クリアでは ${r.lim.toFixed(1)} 以内）`
  : r.kind === "bait" ? `誘導位置（回転方向に合った側）から ${r.dev.toFixed(1)} ヤルム（クリアでは ${r.lim.toFixed(1)} 以内）`
  : `普段は${StratPos.ROLE_NAMES[r.slotRole]}が立つ位置にいた（担当違いの可能性）`);
function groupWhat(g) {
  const why = g.role >= g.n / 2 ? "担当（タンク・ヒーラー／DPS）の配置が逆"
    : g.debuff >= g.n / 2 ? "デバフごとの担当の配置が違う" : "全体の位置が大きく違う";
  return `${g.n}人がクリアログと違う位置（${why}。方式の違いか全体の崩れの可能性があるため、個人のずれには数えていません）`;
}
// 1つの瞬間：立ち位置図1枚と、その瞬間の死亡・判定の表
function renderMoment(m, players) {
  const h = [];
  if (m.snap) h.push(renderSnapshot(m.snap, players, m.checks));
  else if (m.checks.length) h.push(renderStratMap(m.checks[0], players));
  else h.push(`<h4>${esc(m.groups[0].time)} ${esc(m.groups[0].mech)}</h4>`);
  const rows = [];
  for (const d of m.deaths) rows.push([d.ts, d.time, `${esc(d.name)}${deathTag(d, players)}`, `死亡：${esc(d.ability)}<div class="muted">${deathHits(d)}</div>`]);
  for (const r of m.rows) {
    const a = players.get(r.pid);
    rows.push([r.t, r.time, `${esc(a.name)}（${esc(job(a.subType))}）`, `${esc(r.mech)}：${stratWhat(r)}`]);
  }
  for (const g of m.groups) rows.push([g.t, g.time, `<span class="tag">全体</span>`, `${esc(g.mech)}：${groupWhat(g)}`]);
  if (rows.length) {
    h.push(`<div class="scroll"><table><thead><tr><th>時間</th><th>プレイヤー</th><th>内容</th></tr></thead><tbody>`);
    for (const [, tm, who, what] of rows.sort((a, b) => a[0] - b[0])) h.push(`<tr><td>${tm}</td><td>${who}</td><td>${what}</td></tr>`);
    h.push("</tbody></table></div>");
  }
  return h.join("");
}

// 立ち位置ずれの図：点=実際の位置、点線の〇=野良主流（クリアログ）での担当位置（全員分）
function renderStratMap(r, players) {
  const flagged = new Set(r.flags.map((f) => f.pid));
  const pts = new Map(r.pids.map((p, i) => [p, r.pts[i]]));
  const exp = new Map(r.pids.map((p, i) => [p, r.expected[i]]));
  const anc = Object.values(r.anchors).flat();
  const allp = [...pts.values(), ...[...exp.values()].flatMap(([x, y]) => [[x + STRAT_CIRCLE_R, y + STRAT_CIRCLE_R], [x - STRAT_CIRCLE_R, y - STRAT_CIRCLE_R]]), ...anc];
  const cx = 100, cy = 100;
  const half = Math.max(20, ...allp.map(([x, y]) => Math.max(Math.abs(x - cx), Math.abs(y - cy)) + 3));
  const W = 360, k = W / (2 * half);
  const X = (x) => ((x - cx + half) * k).toFixed(1), Y = (y) => ((y - cy + half) * k).toFixed(1);
  const g = [`<svg viewBox="0 0 ${W} ${W}" class="map" role="img" aria-label="${esc(r.time)} ${esc(r.mech)} の立ち位置">`,
    `<rect width="${W}" height="${W}" fill="var(--map-bg)"/>`,
    floorSvg(r.floor, X, Y, k), waymarkSvg(X, Y, k),
    `<circle cx="${X(cx)}" cy="${Y(cy)}" r="${(20 * k).toFixed(1)}" fill="none" stroke="var(--map-line)"/>`,
    `<line x1="${X(cx)}" y1="0" x2="${X(cx)}" y2="${W}" stroke="var(--map-grid)"/>`,
    `<line x1="0" y1="${Y(cy)}" x2="${W}" y2="${Y(cy)}" stroke="var(--map-grid)"/>`,
    `<text x="${(+X(cx) + 4).toFixed(1)}" y="14" fill="var(--muted)" font-size="12">N</text>`];
  for (const [x, y] of anc) {
    g.push(`<rect x="${(+X(x) - 5).toFixed(1)}" y="${(+Y(y) - 5).toFixed(1)}" width="10" height="10" ` +
      `transform="rotate(45 ${X(x)} ${Y(y)})" fill="var(--mirror)" opacity=".8"/>`);
  }
  for (const [pid, [ex, ey]] of exp) {
    g.push(`<circle cx="${X(ex)}" cy="${Y(ey)}" r="${(STRAT_CIRCLE_R * k).toFixed(1)}" fill="none" stroke="#fff" stroke-width="1.5" stroke-dasharray="3 3" ` +
      `opacity="${flagged.has(pid) ? 1 : 0.55}"><title>${esc(players.get(pid).name)} の担当位置（野良主流）</title></circle>`);
  }
  for (const pid of flagged) {
    const [x, y] = pts.get(pid), [ex, ey] = exp.get(pid);
    g.push(`<line x1="${X(x)}" y1="${Y(y)}" x2="${X(ex)}" y2="${Y(ey)}" stroke="var(--bait)" stroke-width="1.5"/>`);
  }
  for (const [pid, [x, y]] of pts) {
    const a = players.get(pid), j = job(a.subType);
    g.push(`<g><title>${esc(a.name)}（${esc(j)}） x=${x.toFixed(1)} y=${y.toFixed(1)}</title>` +
      (flagged.has(pid) ? `<circle cx="${X(x)}" cy="${Y(y)}" r="13.5" fill="none" stroke="var(--bait)" stroke-width="2.5"/>` : "") +
      `<circle cx="${X(x)}" cy="${Y(y)}" r="10" fill="${roleColor(a.subType)}" stroke="var(--map-bg)" stroke-width="1.5"/>` +
      `<text x="${X(x)}" y="${(+Y(y) + 4.5).toFixed(1)}" text-anchor="middle" fill="#fff" font-size="12" font-weight="700">${esc(j.slice(0, 1))}</text></g>`);
  }
  g.push("</svg>");
  const names = [...flagged].map((p) => esc(players.get(p).name)).join("、");
  const typeTxt = typeof r.type === "number" ? `（型${r.type}）` : "";
  return `<h4>${esc(r.time)} ${esc(r.mech)}</h4><div class="snap"><div>この瞬間の立ち位置${typeTxt}（ずれ：${names}）</div>${g.join("")}` +
    `<p class="sub">● 実際の位置（黄色の輪=ずれた人）／ 点線の〇=野良主流の担当位置（クリアした人の中央値。黄線でずれた人とつなぐ）／ ◆ ギミックのオブジェクト ／ 上が北</p></div>`;
}

function render({ rep, players, pulls }, code) {
  const kills = pulls.filter((p) => p.kill).length;

  const h = [`<h2 class="title">${esc(rep.title)}</h2>`,
    `<p class="sub">${pulls.length} プル（クリア ${kills}）・<a href="${SITE}/reports/${code}" target="_blank" rel="noopener">FF Logsで開く</a>・` +
    `全滅確定後${WIPE_TAIL_MS / 1000}秒以内の死亡は「全滅時」、同じ攻撃で${MASS_DEATH_MS / 1000}秒以内に${MASS_DEATH_MIN}人以上死んだものは「巻き込み死」として別集計。` +
    `誘導ビームの延長線上で死んだ人も巻き込み死に数え、ビームを誘導した人を「誘導者の可能性」に出す</p>`];


  h.push("<h3>プル別</h3>");
  for (const p of pulls) {
    const real = p.deaths.filter((d) => !d.wipeTail);
    const res = p.kill ? `<span class="kill">クリア</span>` :
      `<span class="wipe">全滅</span> ${esc(p.lastPhase)}${p.percent != null ? ` 残り${p.percent.toFixed(1)}%` : ""}`;
    let first = "";
    if (real.length && real[0].mass) {
      const bt = p.snaps.find((s) => s.baiter)?.baiter;
      first = ` ／ 最初の死亡：<b>${real[0].mass}人同時</b>（${esc(real[0].phase)} ${esc(real[0].ability)}）` +
        (bt ? ` ／ 誘導者の可能性：<b class="bad">${esc(players.get(Number(bt.pid)).name)}</b>（${esc(job(players.get(Number(bt.pid)).subType))}）`
          : `<span class="tag">巻き込み：誘導・立ち位置ミスの可能性</span>`);
    } else if (real.length && real[0].baitedBy) {
      const b = players.get(real[0].baitedBy);
      first = ` ／ 最初の死亡：<b>${esc(real[0].name)}</b>（${esc(real[0].phase)} ${esc(real[0].ability)}）` +
        `<span class="tag">誘導ビームの巻き込み</span> ／ 誘導者の可能性：<b class="bad">${esc(b.name)}</b>（${esc(job(b.subType))}）`;
    } else if (real.length) {
      first = ` ／ 最初の死亡：<b>${esc(real[0].name)}</b>（${esc(real[0].phase)} ${esc(real[0].ability)}）`;
    }
    if (p.strat && p.strat.rows.length) {
      const c = new Map();
      for (const r of p.strat.rows) c.set(r.name, (c.get(r.name) || 0) + 1);
      first += " ／ 立ち位置ずれ：" + [...c].sort((a, b) => b[1] - a[1]).slice(0, 3).map(([n, k]) => `${esc(n)}×${k}`).join("、");
    }
    h.push(`<details${pulls.length === 1 ? " open" : ""}><summary>#${p.id} ${res}（${p.duration}）${first}</summary>`);
    h.push(`<p class="sub"><a href="${p.link}" target="_blank" rel="noopener">このプルをFF Logsで見る</a> ／ ` +
      `<button type="button" class="link" data-share-pull="${p.id}">ログイン不要の共有リンクをコピー</button><span></span></p>`);
    const { moments, rest } = buildMoments(p);
    for (const m of moments) h.push(renderMoment(m, players));
    if (rest.length) {
      if (moments.length) h.push("<h4>そのほかの死亡</h4>");
      h.push(renderDeaths(rest, players));
    }
    if (p.debuffs.length) {
      h.push(`<h4>ミスのデバフ</h4><div class="scroll"><table><thead><tr><th>時間</th><th>フェーズ</th><th>対象</th><th>デバフ</th><th>直前の被弾（原因候補）</th></tr></thead><tbody>`);
      for (const b of p.debuffs) h.push(`<tr><td>${b.time}</td><td>${esc(b.phase)}</td><td>${esc(b.name)}</td><td>${esc(b.debuff)}</td><td>${esc(b.cause)}</td></tr>`);
      h.push("</tbody></table></div>");
    }
    if (!p.deaths.length && !p.debuffs.length) h.push(`<p class="sub">死亡・ミスデバフなし</p>`);
    if (p.dps) h.push(renderDps(p.dps));
    if (p.strat && p.strat.mechs && p.strat.mechs.length) h.push(renderMechs(p.strat.mechs, players));
    h.push("</details>");
  }
  h.push(`<p class="sub">※ 死亡と「被ダメージ上昇」「ダメージ低下」から機械的に判定しています。処理上わざと付くデバフや、` +
    `他人のミスに巻き込まれた死亡も含まれるので、最終判断はプル別の詳細で確認してください。</p>`);
  $("#result").innerHTML = h.join("");
}

// ---------------------------------------------------------------- Discord に貼る用の文章
const DISCORD_MAX = 1900;  // Discord の1メッセージは2000文字まで（リンクの分を残す）
const plain = (s) => String(s).replace(/<[^>]+>/g, "").replace(/ディレイスペル：/g, "");
function discordText({ rep, players, pulls }, shareUrl) {
  const who = (pid) => { const a = players.get(Number(pid)); return a ? `${a.name}（${job(a.subType)}）` : "?"; };
  const kills = pulls.filter((p) => p.kill).length;
  const lines = [`**${plain(rep.title)}**　${pulls.length}プル（クリア${kills}）`];
  for (const p of pulls) {
    const res = p.kill ? "クリア" : `全滅 ${p.lastPhase.split(":")[0]}${p.percent != null ? ` 残り${p.percent.toFixed(1)}%` : ""}`;
    lines.push("", `**#${p.id} ${res}**（${p.duration}）`);
    const { moments } = buildMoments(p);
    for (const m of moments) {
      const head = m.snap ? m.snap.ability : m.checks.length ? m.checks[0].mech : m.groups[0].mech;
      const items = [];
      for (const r of m.rows) items.push(`${who(r.pid)} ${plain(r.msg || stratWhat(r))}`);
      for (const g of m.groups) items.push(`全体：${g.n}人がクリアログと違う位置`);
      const bt = m.snap && m.snap.baiter;
      if (bt) items.push(`誘導者の可能性：${who(bt.pid)}`);
      const dead = m.deaths.filter((d) => !d.wipeTail).map((d) => d.name);
      if (dead.length) items.push(`死亡：${dead.join("、")}`);
      if (!items.length) continue;
      lines.push(`- ${m.snap ? m.snap.time : m.checks.length ? m.checks[0].time : m.groups[0].time} ${plain(head)}`);
      for (const it of items) lines.push(`  - ${it}`);
    }
    if (!moments.length && p.deaths.length) {
      const d = p.deaths.find((x) => !x.wipeTail) || p.deaths[0];
      lines.push(`- 最初の死亡：${d.name}（${d.time} ${plain(d.ability)}）`);
    }
  }
  let text = lines.join("\n");
  if (text.length > DISCORD_MAX) text = text.slice(0, DISCORD_MAX).replace(/\n[^\n]*$/, "") + "\n…（続きはリンク先）";
  return `${text}\n${shareUrl}`;
}
function addShareButton(data, url) {
  const shareUrl = `${redirectUri()}?url=${encodeURIComponent(url)}`;
  const text = discordText(data, shareUrl);
  const box = document.createElement("div");
  box.className = "share";
  box.innerHTML = `<button type="button" id="share">Discord 用にコピー</button> <span class="sub" id="share-msg">` +
    `要点と結果ページのリンクをコピーします（開いた人も各自 FF Logs へのログインが必要）</span>`;
  $("#result").prepend(box);
  $("#share").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(text); $("#share-msg").textContent = "コピーしました。Discord に貼り付けてください。"; }
    catch {
      // クリップボードが使えないときは、選んでコピーできるように文章を出す
      const ta = document.createElement("textarea");
      ta.value = text; ta.rows = 10; ta.style.width = "100%";
      box.append(ta); ta.select();
      $("#share-msg").textContent = "自動でコピーできませんでした。下の文章をコピーしてください。";
    }
  });
}

// ---------------------------------------------------------------- ログイン不要の共有リンク
// プル1つ分の「瞬間ごとの図と表」を小さな形にして圧縮し、URL の # の後ろに入れる。開いた人はログインなしで見られる。
// そのままだと長い（1,000〜2,000文字）ので、短縮URL（is.gd）で短くしてコピーする
const SHARE_PREFIX = "#s=";
const SHORTENER = "https://is.gd/create.php";
const r1 = (v) => Math.round(v * 10) / 10;
function shareModel({ rep, players, pulls }, code, pullId) {
  const p = pulls.find((x) => x.id === pullId);
  const { moments } = buildMoments(p);
  const used = new Set();
  const floorName = (u) => (u && u.startsWith(FLOOR_BASE) ? u.slice(FLOOR_BASE.length) : "");
  const M = moments.map((m) => {
    const flagged = new Set(m.checks.flatMap((c) => c.flags.map((f) => String(f.pid))));
    const exp = new Map();
    for (const c of [...m.checks].sort((a, b) => b.flags.length - a.flags.length)) {
      c.pids.forEach((pid, i) => {
        const k = String(pid);
        if (!exp.has(k) || (flagged.has(k) && c.flags.some((f) => String(f.pid) === k))) exp.set(k, c.expected[i]);
      });
    }
    const out = { R: [], E: [], P: [] };
    if (m.snap) {
      const sn = m.snap, last = (k) => sn.pos.get(k)[sn.pos.get(k).length - 1];
      const mechs = m.checks.filter((c) => c.mech !== sn.ability).map((c) => ` ／ ${c.mech}`).join("");
      out.h = `${sn.time} ${sn.ability}${mechs}`;
      out.f = floorName(sn.floor);
      out.P = sn.players.map((k) => { used.add(k); const [, x, y] = last(k); return [Number(k), r1(x), r1(y), sn.dead.has(k) ? 1 : 0, flagged.has(k) ? 1 : 0]; });
      out.E = sn.enemies.map((e) => { const [, x, y] = last(e.key); return [r1(x), r1(y), e.boss ? 1 : 0]; });
      if (!m.checks.length && sn.expected) for (const [k, e] of sn.expected) exp.set(k, e);
      if (sn.baiter) { used.add(String(sn.baiter.pid)); out.b = Number(sn.baiter.pid); }
    } else if (m.checks.length) {
      const c = m.checks[0];
      out.h = `${c.time} ${c.mech}`;
      out.f = floorName(c.floor);
      out.P = c.pids.map((pid, i) => { used.add(String(pid)); return [pid, r1(c.pts[i][0]), r1(c.pts[i][1]), 0, flagged.has(String(pid)) ? 1 : 0]; });
    } else {
      out.h = `${m.groups[0].time} ${m.groups[0].mech}`;
    }
    out.X = [...exp].map(([k, e]) => [Number(k), r1(e[0]), r1(e[1])]);
    out.A = m.checks.flatMap((c) => Object.values(c.anchors || {}).flat()).map(([x, y]) => [r1(x), r1(y)]);
    for (const d of m.deaths) {
      used.add(String(d.pid));
      out.R.push([d.ts, d.time, d.pid, plain(deathTag(d, players)), `死亡：${d.ability}`, d.hits.map((x) => `${x.time} ${x.ability} ${fmt(x.amount)}${x.overkill ? `（超過${fmt(x.overkill)}）` : ""}`).join(" ／ ")]);
    }
    for (const r of m.rows) { used.add(String(r.pid)); out.R.push([r.t, r.time, r.pid, "", `${r.mech}：${plain(stratWhat(r))}`, ""]); }
    for (const g of m.groups) out.R.push([g.t, g.time, 0, "全体", `${g.mech}：${groupWhat(g)}`, ""]);
    out.R = out.R.sort((a, b) => a[0] - b[0]).map((r) => r.slice(1));
    return out;
  });
  const pl = {};
  for (const k of used) { const a = players.get(Number(k)); if (a) pl[k] = [a.name, a.subType]; }
  return { v: 1, t: rep.title, c: code, p: { id: p.id, k: p.kill ? 1 : 0, ph: p.lastPhase, pc: p.percent, d: p.duration }, pl, m: M };
}
const b64u = (bytes) => btoa(String.fromCharCode(...bytes)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const unb64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
async function packShare(model) {
  const stream = new Blob([JSON.stringify(model)]).stream().pipeThrough(new CompressionStream("deflate-raw"));
  return b64u(new Uint8Array(await new Response(stream).arrayBuffer()));
}
async function unpackShare(s) {
  const stream = new Blob([unb64u(s)]).stream().pipeThrough(new DecompressionStream("deflate-raw"));
  return JSON.parse(await new Response(stream).text());
}
// is.gd で短縮する（JSONP。登録・キー不要）
function shorten(longUrl) {
  return new Promise((resolve, reject) => {
    const cb = `__isgd${Date.now()}`;
    const sc = document.createElement("script");
    const done = (fn, v) => { clearTimeout(timer); delete window[cb]; sc.remove(); fn(v); };
    const timer = setTimeout(() => done(reject, new Error("短縮サービスから応答がありません")), 10000);
    window[cb] = (r) => (r && r.shorturl ? done(resolve, r.shorturl) : done(reject, new Error((r && r.errormessage) || "短縮できませんでした")));
    sc.onerror = () => done(reject, new Error("短縮サービスにつながりません"));
    sc.src = `${SHORTENER}?format=json&callback=${cb}&url=${encodeURIComponent(longUrl)}`;
    document.head.append(sc);
  });
}
function attachPullShare(data, code) {
  for (const btn of document.querySelectorAll("[data-share-pull]")) {
    btn.addEventListener("click", async () => {
      const msg = btn.nextElementSibling;
      msg.textContent = "　リンクを作っています…";
      let link;
      try {
        link = redirectUri() + SHARE_PREFIX + await packShare(shareModel(data, code, Number(btn.dataset.sharePull)));
      } catch (e) { msg.textContent = `　リンクを作れませんでした：${e.message}`; return; }
      let note = "";
      try { link = await shorten(link); } catch (e) { note = `（短縮できなかったので長いリンクです：${e.message}）`; }
      try { await navigator.clipboard.writeText(link); msg.textContent = `　コピーしました：${link}${note}`; }
      catch { msg.textContent = `　自動でコピーできませんでした。このリンクをコピーしてください：${link}${note}`; }
    });
  }
}
// 共有リンクの図（renderSnapshot と同じ描き方）
function renderSharedMap(m, pl) {
  if (!m.P.length) return "";
  const cx = 100, cy = 100;
  const all = [...m.P.map(([, x, y]) => [x, y]), ...m.E.map(([x, y]) => [x, y]), ...m.X.map(([, x, y]) => [x, y]), ...m.A];
  const half = Math.max(20, ...all.map(([x, y]) => Math.max(Math.abs(x - cx), Math.abs(y - cy)) + 3));
  const W = 460, k = W / (2 * half);
  const X = (x) => ((x - cx + half) * k).toFixed(1), Y = (y) => ((y - cy + half) * k).toFixed(1);
  const g = [`<svg viewBox="0 0 ${W} ${W}" class="map" role="img" aria-label="${esc(m.h)} の立ち位置">`,
    `<rect width="${W}" height="${W}" fill="var(--map-bg)"/>`,
    floorSvg(m.f ? FLOOR_BASE + m.f : null, X, Y, k), waymarkSvg(X, Y, k),
    `<circle cx="${X(cx)}" cy="${Y(cy)}" r="${(20 * k).toFixed(1)}" fill="none" stroke="var(--map-line)"/>`,
    `<line x1="${X(cx)}" y1="0" x2="${X(cx)}" y2="${W}" stroke="var(--map-grid)"/>`,
    `<line x1="0" y1="${Y(cy)}" x2="${W}" y2="${Y(cy)}" stroke="var(--map-grid)"/>`,
    `<text x="${(+X(cx) + 4).toFixed(1)}" y="14" fill="var(--muted)" font-size="12">N</text>`];
  for (const [x, y, boss] of m.E) {
    const [col, sz] = boss ? ["var(--boss)", 14] : ["var(--mirror)", 10];
    g.push(`<rect x="${(+X(x) - sz / 2).toFixed(1)}" y="${(+Y(y) - sz / 2).toFixed(1)}" width="${sz}" height="${sz}" transform="rotate(45 ${X(x)} ${Y(y)})" fill="${col}"/>`);
  }
  for (const [x, y] of m.A) g.push(`<rect x="${(+X(x) - 5).toFixed(1)}" y="${(+Y(y) - 5).toFixed(1)}" width="10" height="10" transform="rotate(45 ${X(x)} ${Y(y)})" fill="var(--mirror)" opacity=".8"/>`);
  const flagged = new Set(m.P.filter((q) => q[4]).map((q) => q[0]));
  const exp = new Map(m.X.map(([pid, x, y]) => [pid, [x, y]]));
  for (const [pid, [ex, ey]] of exp) {
    g.push(`<circle cx="${X(ex)}" cy="${Y(ey)}" r="${(STRAT_CIRCLE_R * k).toFixed(1)}" fill="none" stroke="#fff" stroke-width="1.5" stroke-dasharray="3 3" opacity="${flagged.has(pid) ? 1 : 0.55}"/>`);
  }
  for (const [pid, x, y, , fl] of m.P) {
    if (fl && exp.has(pid)) { const [ex, ey] = exp.get(pid); g.push(`<line x1="${X(x)}" y1="${Y(y)}" x2="${X(ex)}" y2="${Y(ey)}" stroke="var(--bait)" stroke-width="1.5"/>`); }
  }
  for (const [pid, x, y, dead, fl] of m.P) {
    const [name, sub] = pl[pid] || ["?", ""], j = job(sub);
    g.push(`<g><title>${esc(name)}（${esc(j)}）${dead ? "・死亡" : ""} x=${x} y=${y}</title>` +
      (fl ? `<circle cx="${X(x)}" cy="${Y(y)}" r="${dead ? 17 : 13.5}" fill="none" stroke="var(--bait)" stroke-width="2.5"/>` : "") +
      (dead ? `<circle cx="${X(x)}" cy="${Y(y)}" r="13.5" fill="none" stroke="var(--dead)" stroke-width="2.5"/>` : "") +
      `<circle cx="${X(x)}" cy="${Y(y)}" r="10" fill="${roleColor(sub)}" stroke="var(--map-bg)" stroke-width="1.5"/>` +
      `<text x="${X(x)}" y="${(+Y(y) + 4.5).toFixed(1)}" text-anchor="middle" fill="#fff" font-size="12" font-weight="700">${esc(j.slice(0, 1))}</text></g>`);
  }
  g.push("</svg>");
  return `<div class="snap">${g.join("")}<p class="sub">● 青=タンク 緑=ヒーラー 赤=DPS（文字はジョブの頭文字）／ 赤い輪=この攻撃で死亡 ／ ` +
    (flagged.size ? "黄色の輪=立ち位置のずれ（黄線で担当位置とつなぐ）／ " : "") +
    `◆紫=ボス ◆水色=鏡・砂時計など ／ ` + (exp.size ? "点線の〇=野良主流の担当位置（クリアした人の中央値）／ " : "") + "上が北</p></div>";
}
function renderShared(s) {
  const who = (pid) => { const a = s.pl[pid]; return a ? `${a[0]}（${job(a[1])}）` : ""; };
  const p = s.p;
  const res = p.k ? `<span class="kill">クリア</span>` : `<span class="wipe">全滅</span> ${esc(p.ph)}${p.pc != null ? ` 残り${p.pc.toFixed(1)}%` : ""}`;
  const h = [`<h2 class="title">${esc(s.t)}</h2>`,
    `<p class="sub">共有リンク（ログイン不要の写し）・<a href="${SITE}/reports/${encodeURIComponent(s.c)}?fight=${p.id}" target="_blank" rel="noopener">FF Logsで開く</a>・` +
    `<a href="${redirectUri()}?url=${encodeURIComponent(`${SITE}/reports/${s.c}?fight=${p.id}`)}">このツールで詳しく見る（要ログイン）</a></p>`,
    `<h3>#${p.id} ${res}（${esc(p.d)}）</h3>`];
  for (const m of s.m) {
    h.push(`<h4>${esc(m.h)}</h4>`);
    if (m.b) h.push(`<p class="sub">誘導者の可能性：<b class="bad">${esc(who(m.b))}</b></p>`);
    h.push(renderSharedMap(m, s.pl));
    if (m.R.length) {
      h.push(`<div class="scroll"><table><thead><tr><th>時間</th><th>プレイヤー</th><th>内容</th></tr></thead><tbody>`);
      for (const [tm, pid, tag, what, hits] of m.R) {
        h.push(`<tr><td>${esc(tm)}</td><td>${pid ? esc(who(pid)) : ""}${tag ? `<span class="tag">${esc(tag)}</span>` : ""}</td>` +
          `<td>${esc(what)}${hits ? `<div class="muted">${esc(hits)}</div>` : ""}</td></tr>`);
      }
      h.push("</tbody></table></div>");
    }
  }
  if (!s.m.length) h.push(`<p class="sub">このプルには、図にする瞬間がありませんでした。</p>`);
  $("#result").innerHTML = h.join("");
}

// ---------------------------------------------------------------- 起動
async function run(url) {
  const btn = $("#go");
  btn.disabled = true;
  $("#result").innerHTML = "";
  try {
    const { code, fightSel } = parseUrl(url);
    if (!validToken()) { status("FF Logs のログイン画面に移動します…"); await login(url); return; }
    const data = await analyze(code, fightSel);
    render(data, code);
    addShareButton(data, url);
    attachPullShare(data, code);
    status("");
    history.replaceState(null, "", `${redirectUri()}?url=${encodeURIComponent(url)}`);
  } catch (e) {
    if (e.needLogin) { renderAuth(); status(`${e.message}。もう一度「解析」を押すとログイン画面に移動します。`, true); }
    else status(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function init() {
  // ログイン不要の共有リンク：# の後ろの写しをそのまま表示する
  if (location.hash.startsWith(SHARE_PREFIX)) {
    try { renderShared(await unpackShare(location.hash.slice(SHARE_PREFIX.length))); }
    catch (e) { status(`共有リンクを読めませんでした（リンクが途中で切れている可能性があります）：${e.message}`, true); }
  }
  const params = new URLSearchParams(location.search);
  let url = params.get("url");
  if (params.has("code") || params.has("error")) {
    try { url = await finishLogin(params); } catch (e) { status(e.message, true); }
  }
  renderAuth();
  $("#form").addEventListener("submit", (ev) => { ev.preventDefault(); run($("#url").value); });
  $("#reports").addEventListener("change", (ev) => pickReport(ev.target.value));
  $("#fights").addEventListener("change", (ev) => pickFight(ev.target.value));
  $("#more").addEventListener("click", async () => {
    try { await loadMoreReports(); } catch (e) { status(e.message, true); }
  });
  loadPicker();
  if (url) { $("#url").value = url; if (validToken()) run(url); }
}
init();
