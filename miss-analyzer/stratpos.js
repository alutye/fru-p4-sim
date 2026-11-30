// 野良主流の立ち位置チェック（照合のみ）。stratpos.py の check_run と同じ判定。
// テンプレート（strat_templates.json）は strat_learn.py でクリアログから作る。
"use strict";

const StratPos = (() => {
  const HELPER_GAME_ID = 2000000;
  const OCC_GAP_MS = 1500;
  const FIT_ROT_STEP = 15;
  const TRUNC = 6.0;
  const ANCHOR_W = 3.0;
  const ANCHOR_AGE_MS = 2500;
  const POS_MAX_AGE_MS = 3000;
  // 回転するギミック（P3 時間圧縮の砂時計など）。stratpos.py の ROT_* と同じ
  const ROT_GAP_MS = 2500, ROT_MIN_CASTS = 3, ROT_MIN_TURN = 30, ROT_NEAR = 1.0, ROT_LEAD_MS = 10000;
  const ROT_BAIT_NEAR = 5.0, ROT_BAIT_MIN_DEV = 1.5, BAIT_SPOT_NEAR = 3.0;  // 回転するオブジェクトの誘導役（stratpos.py と同じ）
  const pmod = (a, m) => ((a % m) + m) % m;  // Python の % と同じ（負にならない）
  const MIN_DEV = 3.0;
  const SPREAD_K = 1.5;
  const ROLE_MAJ = 0.85;
  const ROLE_PEN = 4.0;
  const SAME_MOMENT_MS = 1000;  // これ以内に当たった別の技のチェックポイントは同じ立ち位置なので1つだけ見る
  const GROUP_MIN = 4;   // 1か所でこの人数以上ずれていたら「パーティ全体の配置が違う」として個人に数えない
  // デバフで担当位置が決まるギミック（stratpos.py の SIG_DEBUFFS と同じ）
  const SIG_DEBUFFS = new Set([
    1004157, 1004158, 1004159,                     // P2 光の暴走
    1002454, 1002455, 1002456, 1002458, 1002459, 1002460, 1002461, 1002462, 1002464, 1002452,  // P3
    1002253, 1002255, 1004160, 1004161,            // P4 光と闇の竜詩
    1003263, 1003264, 1004174, 1002463, 1004208,   // P4 時間結晶
  ]);
  const DEATH_PRE_MS = 500, DEATH_POST_MS = 3000, OVERKILL_NEAR_MS = 1500, SIG_DEATH_LEAD_MS = 1000;  // stratpos.py の death_near
  const deathNear = (run, t) => [...run.deaths.values()].some((d) => t - DEATH_PRE_MS <= d && d <= t + DEATH_POST_MS);
  const HM_WINDOW_MS = 25000;  // 頭上マーカーは、ついてからこの時間を「ついている」とみなす
  const SIG_LEAD_MS = 500, SIG_MAJ = 0.9, SIG_MIN_N = 5, SIG_PEN = 4.0;
  // デバフの種類：同じデバフでも長さ（秒）で処理が変わるので「gameID@秒」で分ける（stratpos.py の sig_key）
  const sigKey = (e) => (e.duration ? `${e.abilityGameID}@${pyRound(e.duration / 1000)}` : String(e.abilityGameID));
  // Python の round（偶数への丸め）と同じ
  const pyRound = (x) => { const f = Math.floor(x), d = x - f; return d > 0.5 ? f + 1 : d < 0.5 ? f : (f % 2 === 0 ? f : f + 1); };
  const CENTER = [100, 100];
  const TANKS = new Set(["Paladin", "Warrior", "DarkKnight", "Gunbreaker"]);
  const HEALERS = new Set(["WhiteMage", "Scholar", "Astrologian", "Sage"]);
  const ROLE_NAMES = { T: "タンク", H: "ヒーラー", D: "DPS" };
  const roleType = (sub) => (TANKS.has(sub) ? "T" : HEALERS.has(sub) ? "H" : "D");
  const dist = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);

  // ---------------------------------------------------------------- イベントから座標などを取り出す
  function makeRun(events, players, npcs, start) {
    const tracks = new Map(), ntracks = new Map(), occ = [], deaths = new Map(), debuffs = new Map(), overkills = [];
    const last = new Map(), cnt = new Map();
    const push = (m, k, v) => { if (!m.has(k)) m.set(k, []); m.get(k).push(v); };
    const helperCasts = new Map();  // "id:instance:ability" -> [[ts, x, y, facing]]
    for (const e of events) {
      if (e.type === "cast" && npcs.has(e.sourceID) && (npcs.get(e.sourceID).gameID || 0) >= HELPER_GAME_ID) {
        const r = e.sourceResources || {};
        if ("facing" in r && "x" in r) push(helperCasts, `${e.sourceID}:${e.sourceInstance || 1}:${e.abilityGameID}`, [e.timestamp, r.x / 100, r.y / 100, r.facing]);
      }
      for (const side of ["source", "target"]) {
        const r = e[side + "Resources"], i = e[side + "ID"];
        if (!r || !("x" in r)) continue;
        if (players.has(i)) push(tracks, i, [e.timestamp, r.x / 100, r.y / 100]);
        else if (npcs.has(i) && (npcs.get(i).gameID || 0) < HELPER_GAME_ID) {
          push(ntracks, `${npcs.get(i).gameID}:${i}:${e[side + "Instance"] || 1}`, [e.timestamp, r.x / 100, r.y / 100]);
        }
      }
      if (e.type === "death" && players.has(e.targetID) && !deaths.has(e.targetID)) deaths.set(e.targetID, e.timestamp);
      if (e.type === "headmarker") {
        // 頭上マーカー：ついた人は sourceID（targetID は -1）。種類は「hm番号」
        const pid = players.has(e.targetID) ? e.targetID : e.sourceID;
        if (players.has(pid)) {
          if (!debuffs.has(pid)) debuffs.set(pid, []);
          debuffs.get(pid).push([`hm${e.markerID}`, e.timestamp, e.timestamp + HM_WINDOW_MS, null]);
        }
      }
      if ((e.type === "applydebuff" || e.type === "removedebuff") && SIG_DEBUFFS.has(e.abilityGameID) && players.has(e.targetID)) {
        if (!debuffs.has(e.targetID)) debuffs.set(e.targetID, []);
        const lst = debuffs.get(e.targetID);
        if (e.type === "applydebuff") lst.push([sigKey(e), e.timestamp, Infinity, e.abilityGameID]);
        else {
          for (let k = lst.length - 1; k >= 0; k--) if (lst[k][3] === e.abilityGameID && lst[k][2] === Infinity) { lst[k][2] = e.timestamp; break; }
        }
      }
      if (e.type === "damage" && players.has(e.targetID) && !players.has(e.sourceID)) {
        if (e.overkill) overkills.push(e.timestamp);
        const a = e.abilityGameID;
        if (a == null || a >= 500000) continue;
        if (last.has(a) && e.timestamp - last.get(a) <= OCC_GAP_MS) { last.set(a, e.timestamp); continue; }
        last.set(a, e.timestamp);
        cnt.set(a, (cnt.get(a) || 0) + 1);
        occ.push({ a, k: cnt.get(a), t: e.timestamp });
      }
    }
    // 同じ時刻のサンプルは x, y の順に並べる（stratpos.py の tuple の並べ替えと同じ結果にする）
    for (const v of [...tracks.values(), ...ntracks.values()]) v.sort((x, y) => x[0] - y[0] || x[1] - y[1] || x[2] - y[2]);
    // 補助オブジェクトが続けて撃つ技の向きの増減から、回転方向（+1/-1）を求める
    const rotations = [];
    for (const casts of helperCasts.values()) {
      casts.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || a[3] - b[3]);
      let run = [casts[0]];
      for (const c of [...casts.slice(1), null]) {
        const prev = run[run.length - 1];
        if (c && c[0] - prev[0] <= ROT_GAP_MS && Math.hypot(c[1] - prev[1], c[2] - prev[2]) < 0.5) { run.push(c); continue; }
        if (run.length >= ROT_MIN_CASTS) {
          let turn = 0;
          for (let i = 1; i < run.length; i++) turn += pmod(run[i][3] - run[i - 1][3] + 314.16, 628.32) - 314.16;
          if (Math.abs(turn) >= ROT_MIN_TURN) rotations.push([run[0][1], run[0][2], run[0][0], run[run.length - 1][0], turn > 0 ? 1 : -1]);
        }
        if (c) run = [c];
      }
    }
    return { players, tracks, ntracks, occ, deaths, start, rotations, debuffs, overkills };
  }

  // t の少し前についていたギミックのデバフ（gameID の Set）
  function debuffsAt(run, pid, t) {
    t -= SIG_LEAD_MS;
    return new Set((run.debuffs.get(pid) || []).filter(([, t0, t1]) => t0 <= t && t < t1).map(([d]) => d));
  }

  function posAt(tr, t) {
    let lo = 0, hi = tr.length;
    while (lo < hi) { const m = (lo + hi) >> 1; if (tr[m][0] <= t) lo = m + 1; else hi = m; }
    if (lo === 0) return null;
    const a = tr[lo - 1];
    if (t - a[0] > POS_MAX_AGE_MS) return null;
    if (lo < tr.length) {
      const b = tr[lo];
      if (a[0] < b[0] && b[0] - a[0] <= 1500) {
        const w = (t - a[0]) / (b[0] - a[0]);
        return [a[1] + (b[1] - a[1]) * w, a[2] + (b[2] - a[2]) * w];
      }
    }
    return [a[1], a[2]];
  }

  // t に一番近い座標の記録（t の NEAR_BEFORE_MS 前〜 NEAR_AFTER_MS 後）（stratpos.py の pos_near）
  const NEAR_BEFORE_MS = 1000, NEAR_AFTER_MS = 300;
  function posNear(tr, t) {
    let best = null;
    for (const s of tr) {
      if (s[0] < t - NEAR_BEFORE_MS) continue;
      if (s[0] > t + NEAR_AFTER_MS) break;
      if (!best || Math.abs(s[0] - t) < Math.abs(best[0] - t)) best = s;
    }
    return best ? [best[1], best[2]] : posAt(tr, t);
  }
  function snapshotNear(run, t) {
    const pts = [], pids = [];
    for (const pid of run.players.keys()) {
      if (run.deaths.has(pid) && run.deaths.get(pid) < t) continue;
      const tr = run.tracks.get(pid);
      const p = tr ? posNear(tr, t) : null;
      if (p) { pts.push(p); pids.push(pid); }
    }
    return { pts, pids };
  }

  function snapshot(run, t) {
    const pts = [], pids = [];
    for (const pid of run.players.keys()) {
      if (run.deaths.has(pid) && run.deaths.get(pid) <= t) continue;
      const tr = run.tracks.get(pid);
      const p = tr ? posAt(tr, t) : null;
      if (p) { pts.push(p); pids.push(pid); }
    }
    return { pts, pids };
  }

  function objects(run, t) {
    const out = [];
    for (const [key, tr] of run.ntracks) {
      let i = tr.length;
      while (i && tr[i - 1][0] > t) i--;
      if (i && t - tr[i - 1][0] <= ANCHOR_AGE_MS) out.push([key.split(":")[0], [tr[i - 1][1], tr[i - 1][2]]]);
    }
    return out;
  }
  function anchors(run, t) {
    const out = {};
    for (const [kind, p] of objects(run, t)) (out[kind] = out[kind] || []).push(p);
    return out;
  }
  // t 時点で回転しているオブジェクト（砂時計など） [[種類, [x, y], +1/-1]]
  function rotAnchors(run, t) {
    const out = [];
    for (const [kind, p] of objects(run, t)) {
      const rot = run.rotations.find(([x, y, t0, t1]) => t0 - ROT_LEAD_MS <= t && t <= t1 && Math.hypot(p[0] - x, p[1] - y) <= ROT_NEAR);
      if (rot) out.push([kind, p, rot[4]]);
    }
    return out;
  }
  // 回転するオブジェクト a から見た座標軸：u=外向き（中心→a）、v=回転方向に90°
  function localFrame(a, sign) {
    const dx = a[0] - CENTER[0], dy = a[1] - CENTER[1], n = Math.hypot(dx, dy) || 1;
    const u = [dx / n, dy / n];
    return [u, [-u[1] * sign, u[0] * sign]];
  }
  // 回転するオブジェクトの誘導役（一番近い人）と学習済みの誘導位置 [[番号, [x, y, 半径], ずれ, 許容]]
  function rotBaits(cp, run, t, pts) {
    const rb = cp.rot_bait || {};
    const out = [];
    for (const [kind, a, sign] of rotAnchors(run, t)) {
      if (!(kind in rb) || !pts.length) continue;
      let i = 0;
      pts.forEach((p, k) => { if (dist(p, a) < dist(pts[i], a)) i = k; });
      if (dist(pts[i], a) > ROT_BAIT_NEAR) continue;
      const [lu, lv] = rb[kind].offset, r = rb[kind].p90;
      const [u, v] = localFrame(a, sign);
      const spot = [a[0] + lu * u[0] + lv * v[0], a[1] + lu * u[1] + lv * v[1]];
      out.push([i, [spot[0], spot[1], Math.max(RANGE_MIN, r)], dist(pts[i], spot), Math.max(ROT_BAIT_MIN_DEV, r + 0.5)]);
    }
    return out;
  }

  // 誘導役の判定に使うデバフの組（全員についているデバフは除く）（stratpos.py の bait_sig）
  function baitSig(run, pids, t) {
    const own = new Map(pids.map((p) => [p, debuffsAt(run, p, t)]));
    const sets = [...own.values()];
    const common = sets.length ? new Set([...sets[0]].filter((d) => sets.every((x) => x.has(d)))) : new Set();
    return new Map([...own].map(([p, d]) => [p, [...d].filter((x) => !common.has(x)).sort().join("+")]));
  }

  // 誘導されなかった回転するオブジェクトの誘導位置（stratpos.py の _unbaited）
  function unbaited(cp, run, t, pts) {
    const rb = cp.rot_bait || {};
    const out = [];
    for (const [kind, a, sign] of rotAnchors(run, t)) {
      if (!(kind in rb) || pts.some((p) => dist(p, a) <= ROT_BAIT_NEAR)) continue;
      const [lu, lv] = rb[kind].offset, r = rb[kind].p90;
      const [u, v] = localFrame(a, sign);
      out.push([a[0] + lu * u[0] + lv * v[0], a[1] + lu * u[1] + lv * v[1], Math.max(RANGE_MIN, r)]);
    }
    return out;
  }

  // ---------------------------------------------------------------- ハンガリー法
  function hungarian(cost) {
    const n = cost.length, m = cost[0].length, INF = Infinity;
    const u = new Array(n + 1).fill(0), v = new Array(m + 1).fill(0);
    const p = new Array(m + 1).fill(0), way = new Array(m + 1).fill(0);
    for (let i = 1; i <= n; i++) {
      p[0] = i;
      let j0 = 0;
      const minv = new Array(m + 1).fill(INF), used = new Array(m + 1).fill(false);
      do {
        used[j0] = true;
        const i0 = p[j0];
        let delta = INF, j1 = 0;
        for (let j = 1; j <= m; j++) {
          if (!used[j]) {
            const cur = cost[i0 - 1][j - 1] - u[i0] - v[j];
            if (cur < minv[j]) { minv[j] = cur; way[j] = j0; }
            if (minv[j] < delta) { delta = minv[j]; j1 = j; }
          }
        }
        for (let j = 0; j <= m; j++) {
          if (used[j]) { u[p[j]] += delta; v[j] -= delta; } else minv[j] -= delta;
        }
        j0 = j1;
      } while (p[j0] !== 0);
      do { const j1 = way[j0]; p[j0] = p[j1]; j0 = j1; } while (j0);
    }
    const res = new Array(n).fill(0);
    for (let j = 1; j <= m; j++) if (p[j]) res[p[j] - 1] = j - 1;
    return res;
  }

  const tcost = (a, b) => Math.min(dist(a, b), TRUNC) ** 2;
  function assign(obs, tmpl) {
    if (!obs.length || !tmpl.length) return [];
    if (obs.length <= tmpl.length) return hungarian(obs.map((a) => tmpl.map((b) => tcost(a, b)))).map((tj, oi) => [oi, tj]);
    return hungarian(tmpl.map((a) => obs.map((b) => tcost(a, b)))).map((oi, tj) => [oi, tj]);
  }

  // ---------------------------------------------------------------- 重ね合わせ
  function transform(pts, th, refl, tx, ty) {
    const cs = Math.cos(th), sn = Math.sin(th);
    return pts.map(([x0, y0]) => {
      let x = x0 - CENTER[0]; const y = y0 - CENTER[1];
      if (refl) x = -x;
      return [CENTER[0] + cs * x - sn * y + tx, CENTER[1] + sn * x + cs * y + ty];
    });
  }
  function untransform(pts, th, refl, tx, ty) {
    const cs = Math.cos(th), sn = Math.sin(th);
    return pts.map(([x0, y0]) => {
      const x1 = x0 - CENTER[0] - tx, y1 = y0 - CENTER[1] - ty;
      let x = cs * x1 + sn * y1; const y = -sn * x1 + cs * y1;
      if (refl) x = -x;
      return [CENTER[0] + x, CENTER[1] + y];
    });
  }

  function fit(pts, tmpl, anc, tanc) {
    const kinds = Object.keys(anc).filter((k) => k in tanc);
    const c = CENTER;
    const evaluate = (th, refl, tx, ty) => {
      const q = transform(pts, th, refl, tx, ty);
      const pairs = assign(q, tmpl);
      const res = new Map(pairs.map(([oi, tj]) => [oi, dist(q[oi], tmpl[tj])]));
      let cost = 0;
      for (const r of res.values()) cost += Math.min(r, TRUNC) ** 2;
      const apairs = [];
      for (const k of kinds) {
        const qa = transform(anc[k], th, refl, tx, ty);
        for (const [oi, tj] of assign(qa, tanc[k])) {
          const d = dist(qa[oi], tanc[k][tj]);
          cost += ANCHOR_W * Math.min(d, TRUNC) ** 2;
          apairs.push([anc[k][oi], tanc[k][tj], d]);
        }
      }
      return { q, pairs, res, cost, apairs };
    };
    let best = null;
    for (const refl of [false, true]) {
      for (let deg = 0; deg < 360; deg += FIT_ROT_STEP) {
        let th = deg * Math.PI / 180, tx = 0, ty = 0;
        for (let it = 0; it < 4; it++) {
          const { pairs, res, apairs } = evaluate(th, refl, tx, ty);
          const W = pairs.filter(([oi]) => res.get(oi) < TRUNC).map(([oi, tj]) => [pts[oi], tmpl[tj], 1]);
          for (const [a, b, d] of apairs) if (d < TRUNC) W.push([a, b, ANCHOR_W]);
          if (W.length < 3) break;
          const P = W.map(([a, , w]) => [refl ? -(a[0] - c[0]) : a[0] - c[0], a[1] - c[1], w]);
          const Q = W.map(([, b]) => [b[0] - c[0], b[1] - c[1]]);
          let sw = 0, pmx = 0, pmy = 0, qmx = 0, qmy = 0;
          P.forEach((p, i) => { sw += p[2]; pmx += p[0] * p[2]; pmy += p[1] * p[2]; qmx += Q[i][0] * p[2]; qmy += Q[i][1] * p[2]; });
          pmx /= sw; pmy /= sw; qmx /= sw; qmy /= sw;
          let sxx = 0, sxy = 0;
          P.forEach((p, i) => {
            const ax = p[0] - pmx, ay = p[1] - pmy, bx = Q[i][0] - qmx, by = Q[i][1] - qmy;
            sxx += p[2] * (ax * bx + ay * by);
            sxy += p[2] * (ax * by - ay * bx);
          });
          th = Math.atan2(sxy, sxx);
          const cs = Math.cos(th), sn = Math.sin(th);
          tx = qmx - (cs * pmx - sn * pmy);
          ty = qmy - (sn * pmx + cs * pmy);
        }
        const { q, pairs, res, cost } = evaluate(th, refl, tx, ty);
        if (!best || cost < best.cost) {
          const asg = new Array(pts.length).fill(0);
          for (const [oi, tj] of pairs) asg[oi] = tj;
          best = { assign: asg, cost, aligned: q, params: [th, refl, tx, ty] };
        }
      }
    }
    return best;
  }

  // ---------------------------------------------------------------- 照合
  function slotRole(tp, j) {
    const c = (tp.roles || [])[j] || {};
    const n = Object.values(c).reduce((a, b) => a + b, 0);
    if (!n) return null;
    const [r, k] = Object.entries(c).sort((a, b) => b[1] - a[1])[0];
    return k / n >= ROLE_MAJ ? r : null;
  }

  // 担当位置 j のデバフの条件 [持っているはずのデバフ, 持っていないはずのデバフ]（stratpos.py の slot_sig）
  function slotSig(tp, j) {
    const sigs = tp.debuffs;
    if (!sigs || tp.n < SIG_MIN_N) return [new Set(), new Set()];
    const n = tp.n, rate = (k, d) => (sigs[k][d] || 0) / n;
    const ids = new Set(sigs.flatMap((c) => Object.keys(c)));
    const have = new Set(), lack = new Set();
    for (const d of ids) {
      if (rate(j, d) >= SIG_MAJ && sigs.some((_, k) => rate(k, d) <= 1 - SIG_MAJ)) have.add(d);
      if (rate(j, d) <= 1 - SIG_MAJ && sigs.some((_, k) => rate(k, d) >= SIG_MAJ)) lack.add(d);
    }
    return [have, lack];
  }
  // 位置で割り当てた担当位置がデバフに合わない人を、デバフに合う担当位置に割り当て直す（stratpos.py の _sig_reassign）
  function sigReassign(best) {
    const { ss, own, asg } = best;
    const bad = asg.map((j, i) => [i, j]).filter(([i, j]) => !sigOk(ss[j], own[i])).map(([i]) => i);
    const out = new Map();
    if (!bad.length) return out;
    const al = best.fr.aligned, slots = best.slots;
    const avail = [...bad.map((i) => asg[i]), ...slots.map((_, j) => j).filter((j) => !asg.includes(j))];
    const cost = bad.map((i) => avail.map((j) => dist(al[i], slots[j]) ** 2 + (sigOk(ss[j], own[i]) ? 0 : 1e6)
      - 1e4 * [...ss[j][0]].filter((d) => own[i].has(d)).length));
    const sel = hungarian(cost);
    const nw = new Map(bad.map((i, c) => [i, avail[sel[c]]]));
    for (const [i, j2] of nw) {
      if (!sigOk(ss[j2], own[i])) continue;
      const partner = bad.find((k) => k !== i && asg[k] === j2 && nw.get(k) === asg[i]);
      out.set(i, [j2, dist(al[i], slots[j2]), partner === undefined ? null : partner]);
    }
    return out;
  }
  const sigOk = ([have, lack], own) => [...have].every((d) => own.has(d)) && ![...lack].some((d) => own.has(d));
  function sigMsg(cp, [have, lack], own, rules) {
    const names = cp.debuff_names || {};
    const nm = (ds) => {
      ds = [...ds].sort();
      const named = ds.filter((d) => !String(names[d] || "").startsWith("Unknown"));
      return (named.length ? named : ds).map((d) => `「${names[d] ?? d}」`).join("・");
    };
    const want = have.size ? `${nm(have)}の人` : `${nm([...lack].filter((d) => own.has(d)))}がない人`;
    const rel = new Set(rules.flatMap(([h, l]) => [...h, ...l]));  // 担当位置の違いに関係するデバフだけ出す
    const mine = [...own].filter((d) => rel.has(d));
    return `普段は${want}が立つ位置にいた（本人のデバフ：${mine.length ? nm(mine) : "なし"}）`;
  }

  // 専用の判定（fofCheck など）で見るので、テンプレートとの比較からは外す技（stratpos.py の TEMPLATE_SKIP_IDS）
  const TEMPLATE_SKIP_IDS = new Set([40156, 40142, 40143]);

  // onlyDeaths=true なら、死亡が発生したギミックだけを見る（stratpos.py の check_run の only_deaths）
  function checkRun(templates, run, onlyDeaths = false) {
    const out = [];
    const occ = new Map(run.occ.map((o) => [`${o.a}:${o.k}`, o.t]));
    const fd = Math.min(Infinity, ...run.deaths.values());
    const seen = [];  // 比べた時刻（同じ瞬間の別の技で二重に数えないため）
    for (const cp of templates.checkpoints) {
      if (TEMPLATE_SKIP_IDS.has(cp.ability)) continue;  // 専用の判定があるギミック
      const t = occ.get(`${cp.ability}:${cp.occurrence}`);
      if (t == null || seen.some((s) => Math.abs(t - s) <= SAME_MOMENT_MS)) continue;
      if (onlyDeaths ? !deathNear(run, t) : t > fd) continue;
      // 倒れた人も含めるため直前の座標で見る。前後 OVERKILL_NEAR_MS に致命打があれば、その瞬間の立ち位置で比べる
      const ok = onlyDeaths ? run.overkills.filter((k) => Math.abs(k - t) <= OVERKILL_NEAR_MS) : [];
      const ts = onlyDeaths ? (ok.length ? Math.min(...ok) : t) - 1 : t;
      const { pts, pids } = onlyDeaths ? snapshotNear(run, ts + 1) : snapshot(run, ts);  // 死亡時は一番近い記録
      if (pts.length < 6) continue;
      seen.push(t);
      const anc = anchors(run, ts);
      const roles = pids.map((p) => roleType(run.players.get(p).subType));
      // デバフはギミックの時刻で見る。死亡が発生したギミックは、ギミックと致命打の早い方の SIG_DEATH_LEAD_MS 前で見る
      const sigT = onlyDeaths ? Math.min(t, ts + 1) - SIG_DEATH_LEAD_MS : t;
      const { best, res, expected } = match(cp, run, ts, pts, pids, sigT);
      const { tp, asg } = best;
      const flags = [];
      const baits = new Map(rotBaits(cp, run, ts, pts).map(([i, spot, dev, lim]) => [i, { spot, dev, lim }]));
      const sigfix = sigReassign(best);
      asg.forEach((j, i) => {
        if (sigfix.has(i) && !baits.has(i)) {
          // デバフで担当位置が決まるのに、別のデバフの人の位置にいた：自分のデバフの担当位置と比べる
          const [j2, d2, partner] = sigfix.get(i);
          const [ex, ey] = untransform([best.slots[j2]], ...best.fr.params)[0];
          expected[i] = [ex, ey, Math.max(RANGE_MIN, tp.p90[j2])];
          const lim = Math.max(MIN_DEV, tp.p90[j2] + SPREAD_K);
          if (d2 > lim) {
            const names = cp.debuff_names || {};
            const nm = (ds) => [...ds].sort().filter((d) => !String(names[d] || "").startsWith("Unknown")).map((d) => `「${names[d] ?? d}」`).join("・");
            const haveOwn = best.ss[j2][0], haveHere = best.ss[j][0];
            const msg = `自分のデバフ（${nm(haveOwn)}）の担当位置から ${d2.toFixed(1)} ヤルム離れていた` + (haveHere.size ? `（普段は${nm(haveHere)}の人が立つ位置にいた）` : "");
            flags.push({ pid: pids[i], kind: "debuff", dev: d2, lim, msg, swap: partner != null ? pids[partner] : null });
          }
          return;
        }
        if (baits.has(i)) {
          // 回転するオブジェクトの誘導役は、回転方向に合った誘導位置と比べる
          const b = baits.get(i);
          expected[i] = b.spot;
          if (b.dev > b.lim) flags.push({ pid: pids[i], kind: "bait", dev: b.dev, lim: b.lim });
          return;
        }
        const lim = Math.max(MIN_DEV, tp.p90[j] + SPREAD_K);
        if (res[i] > lim) flags.push({ pid: pids[i], kind: "pos", dev: res[i], lim });
        else if (!sigOk(best.ss[j], best.own[i])) flags.push({ pid: pids[i], kind: "debuff", dev: res[i], msg: sigMsg(cp, best.ss[j], best.own[i], best.ss) });
        else if (best.sr[j] && best.sr[j] !== roles[i]) flags.push({ pid: pids[i], kind: "role", slotRole: best.sr[j], dev: res[i] });
      });
      // 必ず誘導するデバフの人が誘導せず、誘導されなかった砂時計があれば、その人を出す
      const bs = cp.bait_sigs || {};
      const spots = Object.keys(bs).length ? unbaited(cp, run, ts, pts) : [];
      let fl = flags;
      if (spots.length) {
        const sig = baitSig(run, pids, sigT);
        pids.forEach((p, i) => {
          if (!(sig.get(p) in bs) || baits.has(i)) return;
          const sp = spots.reduce((a, q) => (dist(pts[i], q) < dist(pts[i], a) ? q : a));
          fl = fl.filter((f) => !(f.kind === "pos" && dist(expected[pids.indexOf(f.pid)], sp) <= BAIT_SPOT_NEAR));
          expected[i] = sp;
          fl = fl.filter((f) => f.pid !== p);
          const d = dist(pts[i], sp);
          fl.push({ pid: p, kind: "bait", dev: d, lim: sp[2], msg: `${bs[sig.get(p)]}の人は砂時計を誘導するはずが、誘導していなかった（誘導位置から ${d.toFixed(1)} ヤルム）` });
        });
      }
      if (fl !== flags) { flags.length = 0; flags.push(...fl); }
      const group = flags.length >= GROUP_MIN;
      out.push({ cp, t: onlyDeaths ? ts + 1 : t, pids, pts, expected, type: best.ti + 1, flags: group ? [] : flags, groupFlags: group ? flags : [], anchors: anc });
    }
    return out;
  }

  // チェックポイント cp の型に t 時点の立ち位置を重ね、各人を担当位置に割り当てる（stratpos.py の _match）
  function match(cp, run, t, pts, pids, sigT = t) {
    const anc = anchors(run, t);
    const roles = pids.map((p) => roleType(run.players.get(p).subType));
    const own = pids.map((p) => debuffsAt(run, p, sigT));  // デバフはギミックの時刻で見る
    let best = null;
    cp.templates.forEach((tp, ti) => {
      const slots = tp.slots;
      const fr = fit(pts, slots, anc, tp.anchors || {});
      const sr = slots.map((_, j) => slotRole(tp, j));
      const ss = slots.map((_, j) => slotSig(tp, j));
      const cost = fr.aligned.map((a, i) => slots.map((b, j) => tcost(a, b) + (sr[j] && sr[j] !== roles[i] ? ROLE_PEN : 0)
        + (sigOk(ss[j], own[i]) ? 0 : SIG_PEN)));
      const asg = hungarian(cost);
      const tot = asg.reduce((s, j, i) => s + cost[i][j], 0);
      if (!best || tot < best.tot) best = { tot, fr, asg, tp, ti, sr, ss, slots, own };
    });
    const { fr, asg, slots } = best;
    const res = asg.map((j, i) => dist(fr.aligned[i], slots[j]));
    // 各人の担当位置（実座標）と、その担当位置でクリアの人の9割が立っていた範囲（半径）
    const expected = untransform(asg.map((j) => slots[j]), ...fr.params)
      .map(([x, y], i) => [x, y, Math.max(RANGE_MIN, best.tp.p90[asg[i]])]);
    return { best, res, expected };
  }

  const RANGE_MIN = 0.8;  // 図の点線の〇（クリアの人の9割が立っていた範囲）の最小半径（ヤルム）
  const EXPECTED_NEAR_MS = 1500;  // 立ち位置図の時刻からこの範囲に学習済みのギミックがあれば担当位置を重ねる

  // 時刻 t の立ち位置図に重ねる「野良主流の担当位置（クリアログの中央値）」。Map(pid → [x, y]) か null
  function expectedAt(templates, run, t) {
    const occ = new Map(run.occ.map((o) => [`${o.a}:${o.k}`, o.t]));
    let near = null;
    for (const cp of templates.checkpoints) {
      const tc = occ.get(`${cp.ability}:${cp.occurrence}`);
      if (tc == null || Math.abs(tc - t) > EXPECTED_NEAR_MS) continue;
      if (!near || Math.abs(tc - t) < near.d) near = { d: Math.abs(tc - t), cp, tc };
    }
    if (!near) return null;
    const { pts, pids } = snapshot(run, near.tc);
    if (pts.length < 3) return null;
    const { expected } = match(near.cp, run, near.tc, pts, pids);
    for (const [i, spot] of rotBaits(near.cp, run, near.tc, pts)) expected[i] = spot;  // 誘導役は回転方向に合った誘導位置
    return new Map(pids.map((p, i) => [p, expected[i]]));
  }

  // ---------------------------------------------------------------- ギミック別：シンソイルセヴァー（P1）
  // stratpos.py の fof_check と同じ判定（説明はそちらを参照）
  const FOF_CAST_IDS = new Set([40137, 40140]), FOF_MARK_ID = 1001051;
  const FOF_FIRE_IDS = new Set([40156]), FOF_BOLT_IDS = new Set([40142]), FOF_AUTO_IDS = new Set([40116]);
  const FOF_PRIORITY = ["H1", "H2", "MT", "ST", "D1", "D2", "D3", "D4"];
  const FOF_SAME_RANK = { MT: "T", ST: "T", D1: "D12", D2: "D12" };  // 推定ロールのときだけ使う
  // 担当ロールは P1 開幕のサイクロニックブレイク1回目の散開の方角で決める（stratpos.py の OPENING_*）
  const OPENING_KEY = "40145:1";
  const OPENING_SLOTS = { MT: 0, D4: 45, H2: 90, D2: 135, ST: 180, D1: 225, H1: 270, D3: 315 };
  const FOF_FIRE_R = 5.0, FOF_BOLT_DY = 2.1, FOF_BOLT_TOL = 2.5, FOF_SIDE_MARGIN = 1.0, FOF_INTERVAL_MS = 2500;
  const FOF_NAME = "シンソイルセヴァー";
  const PURE_HEALERS = new Set(["WhiteMage", "Astrologian"]);
  const MELEE = new Set(["Monk", "Dragoon", "Ninja", "Samurai", "Reaper", "Viper"]);
  const PHYS_RANGED = new Set(["Bard", "Machinist", "Dancer"]);
  // 開幕の散開が使えないときの推定ロール
  const role8 = (sub, pid, mt) => (TANKS.has(sub) ? (pid === mt ? "MT" : "ST") : HEALERS.has(sub) ? (PURE_HEALERS.has(sub) ? "H1" : "H2")
    : MELEE.has(sub) ? "D1" : PHYS_RANGED.has(sub) ? "D3" : "D4");

  // P1 開幕の散開の方角から担当ロールを決める。決められなければ null
  function openingRoles(run, players) {
    const o = run.occ.find((x) => `${x.a}:${x.k}` === OPENING_KEY);
    if (!o) return null;
    const { pts, pids } = snapshot(run, o.t - 300);
    const pp = pts.map((pt, i) => [pt, pids[i]]).filter(([, p]) => players.has(p));
    const names = Object.keys(OPENING_SLOTS);
    if (pp.length !== names.length) return null;
    const ang = ([x, y]) => ((Math.atan2(x - CENTER[0], -(y - CENTER[1])) * 180 / Math.PI) % 360 + 360) % 360;
    const cost = pp.map(([pt]) => names.map((n) => Math.abs(((ang(pt) - OPENING_SLOTS[n] + 180) % 360 + 360) % 360 - 180)));
    const asg = hungarian(cost);
    return new Map(pp.map(([, p], i) => [p, names[asg[i]]]));
  }

  function fofCheck(events, run) {
    const P = new Map([...run.players].filter(([p]) => (run.tracks.get(p) || []).length));
    const stE = events.find((e) => e.type === "begincast" && FOF_CAST_IDS.has(e.abilityGameID));
    if (!stE) return [];
    const st = stE.timestamp;
    const marks = events.filter((e) => e.type === "applydebuff" && e.abilityGameID === FOF_MARK_ID && P.has(e.targetID)
      && st - 1000 <= e.timestamp && e.timestamp <= st + 15000).slice(0, 4);
    const isRes = (id) => FOF_FIRE_IDS.has(id) || FOF_BOLT_IDS.has(id);
    const casts = events.filter((e) => e.type === "cast" && isRes(e.abilityGameID) && st < e.timestamp && e.timestamp < st + 30000);
    const tethers = [];
    for (const c of casts) {
      const i = Math.round((c.timestamp - casts[0].timestamp) / FOF_INTERVAL_MS);
      if (i >= marks.length || tethers.some((t) => t.n === i + 1)) continue;
      const hit = events.find((e) => e.type === "damage" && e.abilityGameID === c.abilityGameID && e.timestamp >= c.timestamp);
      if (!hit) continue;
      tethers.push({ n: i + 1, pid: marks[i].targetID, fire: FOF_FIRE_IDS.has(c.abilityGameID), t: hit.timestamp - 300, west: i % 2 === 0 });
    }
    if (!tethers.length) return [];
    let roles = openingRoles(run, P), sameRank = {};
    if (!roles) {  // 開幕の散開が使えないときは推定（MT/ST と D1/D2 は区別しない）
      const autos = new Map();
      for (const e of events) {
        if (e.type === "damage" && FOF_AUTO_IDS.has(e.abilityGameID) && P.has(e.targetID) && e.timestamp < st) autos.set(e.targetID, (autos.get(e.targetID) || 0) + 1);
      }
      let mt = null;
      for (const [p, n] of autos) if (mt === null || n > autos.get(mt)) mt = p;
      roles = new Map([...P].map(([p, a]) => [p, role8(a.subType, p, mt)]));
      sameRank = FOF_SAME_RANK;
    }
    const tpids = new Set(marks.map((m) => m.targetID));
    const sideOf = new Map(marks.map((m, i) => [m.targetID, i % 2 === 0]));
    let either = [];
    if (marks.length === 4) {
      const unt = [...P.keys()].filter((p) => !tpids.has(p)).sort((a, b) => FOF_PRIORITY.indexOf(roles.get(a)) - FOF_PRIORITY.indexOf(roles.get(b)));
      unt.forEach((p, k) => sideOf.set(p, k < 2));
      const rank = (p) => sameRank[roles.get(p)] || roles.get(p);
      if (unt.length === 4 && rank(unt[1]) === rank(unt[2])) either = unt.filter((p) => rank(p) === rank(unt[1]));
    }
    const fd = Math.min(Infinity, ...run.deaths.values());
    const out = [], reported = new Set();
    const side = (w) => (w ? "西" : "東");
    for (const t of tethers) {
      if (t.t > fd) break;
      const { pts, pids } = snapshot(run, t.t);
      if (!pids.includes(t.pid)) continue;
      const pos = new Map(pids.map((p, i) => [p, pts[i]]));
      const [x0, y0] = pos.get(t.pid);
      const color = t.fire ? "火" : "雷";
      const expected = new Map([...pos].map(([p, [x, y]]) => [p, [x, y, RANGE_MIN]]));
      const flags = [];
      const wrongSide = new Set();  // 東西を間違えた人（組の中の立ち方は判定しない。二重に数えないため）
      const flag = (p, key, msg, exp) => {
        expected.set(p, [exp[0], exp[1], RANGE_MIN]);
        if (!reported.has(`${p}:${key}`)) {
          reported.add(`${p}:${key}`);
          flags.push({ pid: p, kind: "fof", msg, dev: dist(pos.get(p), exp) });
        }
      };
      const ei = either.filter((p) => pos.has(p) && Math.abs(pos.get(p)[0] - 100) > FOF_SIDE_MARGIN);
      if (ei.length === 2 && (pos.get(ei[0])[0] < 100) === (pos.get(ei[1])[0] < 100)) {
        const here = pos.get(ei[0])[0] < 100;
        const names = ei.map((p) => roles.get(p)).join("・");
        for (const p of ei) wrongSide.add(p);
        for (const p of ei) flag(p, "side", `無色の${names}のどちらか一方は${side(!here)}で処理するはずが、2人とも${side(here)}にいた`, [200 - pos.get(p)[0], pos.get(p)[1]]);
      }
      for (const [p, [x, y]] of pos) {
        if (!sideOf.has(p) || either.includes(p) || Math.abs(x - 100) <= FOF_SIDE_MARGIN) continue;
        if ((x < 100) !== sideOf.get(p)) {
          wrongSide.add(p);
          const who = tpids.has(p) ? `線${marks.findIndex((m) => m.targetID === p) + 1}の人` : `無色（優先 ${roles.get(p)}）`;
          flag(p, "side", `${who}は${side(sideOf.get(p))}で処理するはずが${side(!sideOf.get(p))}にいた`, [200 - x, y]);
        }
      }
      const group = [...pos.keys()].filter((p) => p !== t.pid && !wrongSide.has(p) &&
        (either.includes(p) ? (pos.get(p)[0] < 100) === t.west : sideOf.get(p) === t.west));
      if (t.fire) {
        for (const p of group) {
          const d = dist(pos.get(p), [x0, y0]);
          if (d > FOF_FIRE_R) flag(p, `fire${t.n}`, `火の線（${t.n}本目）の頭割りから${d.toFixed(1)}ヤルム離れていた`, [x0, y0]);
        }
      } else {
        const spots = [[x0, y0 - FOF_BOLT_DY], [x0, y0 + FOF_BOLT_DY]];
        const unt = group.filter((p) => !tpids.has(p));
        if (unt.length === 2) {
          const [a, b] = unt;
          const c1 = dist(pos.get(a), spots[0]) + dist(pos.get(b), spots[1]);
          const c2 = dist(pos.get(a), spots[1]) + dist(pos.get(b), spots[0]);
          const pairs = c1 <= c2 ? [[a, spots[0]], [b, spots[1]]] : [[a, spots[1]], [b, spots[0]]];
          for (const [p, sp] of pairs) {
            const d = dist(pos.get(p), sp);
            if (d > FOF_BOLT_TOL) flag(p, `bolt${t.n}`, `雷の線（${t.n}本目）の${sp[1] < y0 ? "北" : "南"}の位置から${d.toFixed(1)}ヤルムずれていた`, sp);
          }
        }
      }
      out.push({ cp: { name: FOF_NAME, occurrence: t.n, ability: null }, t: t.t, pids, pts, expected: pids.map((p) => expected.get(p)),
        type: color, flags, groupFlags: [], anchors: {}, mechLabel: `${FOF_NAME}（${t.n}本目・${color}）` });
    }
    return out;
  }

  // ---------------------------------------------------------------- ギミック別：アポカリプス（P3）（stratpos.py の apoc_check）
  // 水の同じ秒数の2人、無職の2人は、それぞれ優先順位が上の人が同じ組（優先側）に入る。MT と ST、H1 と H2 はどちらでもよい
  const APOC_WATER_ID = 1002461, APOC_HIT_ID = 40271, APOC_NEAR_MS = 5000, APOC_BATCH_MS = 1000, APOC_NAME = "アポカリプス";
  const APOC_EITHER = [["MT", "ST"], ["H1", "H2"]];
  const isEither = (a, b) => APOC_EITHER.some(([x, y]) => (a === x && b === y) || (a === y && b === x));

  function twoGroups(pts) {
    const n = pts.length;
    let a = 0, b = 1, far = -1;
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) { const d = dist(pts[i], pts[j]); if (d > far) { a = i; b = j; far = d; } }
    const cen = [pts[a], pts[b]];
    let lab = new Array(n).fill(0);
    for (let it = 0; it < 10; it++) {
      lab = pts.map((p) => (dist(p, cen[0]) <= dist(p, cen[1]) ? 0 : 1));
      for (const g of [0, 1]) {
        const m = pts.filter((_, i) => lab[i] === g);
        if (m.length) cen[g] = [m.reduce((s, p) => s + p[0], 0) / m.length, m.reduce((s, p) => s + p[1], 0) / m.length];
      }
    }
    return { lab, cen };
  }

  function apocCheck(events, run) {
    const P = new Map([...run.players].filter(([p]) => (run.tracks.get(p) || []).length));
    const apps = events.filter((e) => e.type === "applydebuff" && e.abilityGameID === APOC_WATER_ID && P.has(e.targetID) && e.duration);
    let batch = null;
    for (let i = 0; i < apps.length; i++) {
      const b = apps.slice(i).filter((x) => x.timestamp - apps[i].timestamp <= APOC_BATCH_MS);
      const durs = new Map();
      for (const x of b) durs.set(x.duration, (durs.get(x.duration) || 0) + 1);
      if (b.length === 6 && durs.size === 3 && [...durs.values()].every((v) => v === 2)) { batch = b; break; }
    }
    if (!batch) return [];
    const roles = openingRoles(run, P);
    if (!roles) return [];
    const t0 = batch[0].timestamp;
    const waters = [...new Set(batch.map((x) => x.duration))].sort((a, b) => a - b);
    const units = waters.map((d) => [`水（${pyRound(d / 1000)}秒）`, batch.filter((x) => x.duration === d).map((x) => x.targetID)]);
    const wset = new Set(batch.map((x) => x.targetID));
    const non = [...P.keys()].filter((p) => !wset.has(p) && roles.has(p));
    if (non.length === 2) units.push(["無職", non]);
    const prio = (p) => FOF_PRIORITY.indexOf(roles.get(p));
    const hits = run.occ.filter((o) => o.a === APOC_HIT_ID && o.t > t0).map((o) => o.t);
    const out = [];
    waters.forEach((d, k) => {
      const near = hits.filter((h) => Math.abs(h - (t0 + d)) <= APOC_NEAR_MS);
      if (!near.length) return;
      const t = near.reduce((a, h) => (Math.abs(h - (t0 + d)) < Math.abs(a - (t0 + d)) ? h : a)) - 300;
      const { pts, pids } = snapshot(run, t);
      if (pts.length < 6) return;
      const { lab, cen } = twoGroups(pts);
      const cl = new Map(pids.map((p, i) => [p, lab[i]]));
      const votes = [0, 0];
      for (const [, u] of units) {
        const rs = u.map((p) => roles.get(p));
        if (u.length !== 2 || rs.includes(undefined) || isEither(rs[0], rs[1])) continue;
        const [hi, lo] = [...u].sort((a, b) => prio(a) - prio(b));
        if (cl.has(hi)) votes[cl.get(hi)] += 1;
        if (cl.has(lo)) votes[1 - cl.get(lo)] += 1;
      }
      if (votes[0] === votes[1]) return;
      const hc = votes[0] > votes[1] ? 0 : 1;
      const flags = [], exp = new Map(pids.map((p) => [p, cl.get(p)]));
      const pos = new Map(pids.map((p, i) => [p, pts[i]]));
      for (const [label, u] of units) {
        if (u.length !== 2) continue;
        const [ra, rb] = u.map((p) => roles.get(p));
        if (isEither(ra, rb)) {
          if (u.every((p) => cl.has(p)) && cl.get(u[0]) === cl.get(u[1])) {
            for (const p of u) flags.push({ pid: p, kind: "apoc", dev: 0, msg: `${label}の${ra}・${rb}が同じ組にいた（どちらか一方は反対の組のはず）` });
          }
          continue;
        }
        const [hi, lo] = [...u].sort((a, b) => prio(a) - prio(b));
        for (const [p, want] of [[hi, hc], [lo, 1 - hc]]) {
          if (!cl.has(p)) continue;
          exp.set(p, want);
          if (cl.get(p) !== want) {
            const partner = p === hi ? lo : hi, side = want === hc ? "優先側" : "非優先側";
            const msg = cl.get(partner) === cl.get(p)
              ? `${label}（優先 ${roles.get(p)}）は${roles.get(partner)}と別の${side}の組のはずが、同じ組にいた`
              : `${label}（優先 ${roles.get(p)}）は${side}の組のはずが反対の組にいた`;
            flags.push({ pid: p, kind: "apoc", dev: dist(pos.get(p), cen[want]), msg });
          }
        }
      }
      out.push({ cp: { name: APOC_NAME, occurrence: k + 1, ability: null }, t, pids, pts,
        expected: pids.map((p) => [cen[exp.get(p)][0], cen[exp.get(p)][1], 2.0]), type: "頭割り",
        flags, groupFlags: [], anchors: {}, mechLabel: `${APOC_NAME}（${k + 1}回目の頭割り）` });
    });
    return out;
  }

  // ---------------------------------------------------------------- ギミック別：塔の人数不足（P1 バーンストライク）（stratpos.py の tower_check）
  const TOWER_FAIL_IDS = new Set([40136]), TOWER_SOAK_IDS = new Set([40125, 40126, 40127, 40135]), TOWER_TANK_IDS = new Set([40169]);
  const TOWER_WINDOW_MS = 5000, TOWER_NAME = "バーンストライクの塔";
  const DIRS = ["北", "北東", "東", "南東", "南", "南西", "西", "北西"];
  const dirName = (p) => DIRS[Math.floor((((Math.atan2(p[0] - CENTER[0], -(p[1] - CENTER[1])) * 180 / Math.PI) % 360 + 360) % 360 + 22.5) / 45) % 8];
  const srcXY = (e) => (e.sourceResources && "x" in e.sourceResources ? [e.sourceResources.x / 100, e.sourceResources.y / 100] : null);

  function towerCheck(events, run) {
    const out = [];
    const fails = events.filter((e) => e.type === "cast" && TOWER_FAIL_IDS.has(e.abilityGameID) && srcXY(e));
    fails.forEach((fe, idx) => {
      const T = srcXY(fe), tf = fe.timestamp;
      const casts = events.filter((e) => e.type === "cast" && TOWER_SOAK_IDS.has(e.abilityGameID) && tf - TOWER_WINDOW_MS <= e.timestamp && e.timestamp <= tf);
      const same = casts.filter((e) => srcXY(e) && dist(srcXY(e), T) <= 1.0);
      if (!same.length) return;
      const last = same[same.length - 1], tc = last.timestamp;
      const towers = casts.filter((e) => srcXY(e)).map(srcXY);
      const dmg = events.filter((e) => e.type === "damage" && tc <= e.timestamp && e.timestamp <= tc + 1500 && run.players.has(e.targetID));
      const busy = new Set(dmg.filter((e) => TOWER_SOAK_IDS.has(e.abilityGameID) || TOWER_TANK_IDS.has(e.abilityGameID)).map((e) => e.targetID));
      const here = dmg.filter((e) => e.abilityGameID === last.abilityGameID).map((e) => e.targetID);
      const hereT = dmg.filter((e) => e.abilityGameID === last.abilityGameID).map((e) => e.timestamp);
      const t = hereT.length ? Math.min(...hereT) : tc + 600;
      const { pts, pids } = snapshot(run, t);
      const pos = new Map(pids.map((p, i) => [p, pts[i]]));
      const cand = pids.filter((p) => !busy.has(p));
      if (!cand.length) return;
      const late = cand.reduce((a, p) => (dist(pos.get(p), T) < dist(pos.get(a), T) ? p : a));
      const d0 = dist(pos.get(late), T);
      const L = snapshot(run, tf), li = L.pids.indexOf(late);
      const d1 = li >= 0 ? dist(L.pts[li], T) : null;
      const where = dirName(T);
      const msg = `${where}の塔（${here.length}人しか入っていなかった）に入るのが遅れた可能性：塔の解決の瞬間に塔の中心から${d0.toFixed(1)}ヤルム` +
        (d1 != null ? `（大爆発の時点で${d1.toFixed(1)}ヤルム）` : "");
      const fb = events.filter((e) => e.type === "damage" && TOWER_FAIL_IDS.has(e.abilityGameID) && e.timestamp >= tf).map((e) => e.timestamp);
      const tb = fb.length ? Math.min(...fb) : tf;
      out.push({ cp: { name: TOWER_NAME, occurrence: idx + 1, ability: null }, t: tb, pids, pts,
        expected: pids.map((p) => (p === late ? [T[0], T[1], 3.0] : [pos.get(p)[0], pos.get(p)[1], 0.8])), type: "塔",
        flags: [{ pid: late, kind: "tower", dev: d0, msg }], groupFlags: [], anchors: { tower: towers },
        mechLabel: `${TOWER_NAME}（${where}の塔で大爆発）` });
    });
    return out;
  }

  // ---------------------------------------------------------------- ギミック別：頭割りの人数不足（stratpos.py の stack_check）
  const STACK_HITS = new Map([[40271, 1002461]]), STACK_SIZE = 4, STACK_FAR = 6.0, STACK_GROUP = 6.0, STACK_NAME = "ダークウォタガ（頭割り）";

  function stackCheck(events, run) {
    const out = [];
    for (const o of run.occ) {
      if (!STACK_HITS.has(o.a)) continue;
      const t = o.t, debuff = STACK_HITS.get(o.a);
      const dmg = events.filter((e) => e.type === "damage" && e.abilityGameID === o.a && t <= e.timestamp && e.timestamp <= t + 1500 && run.players.has(e.targetID));
      if (!dmg.some((e) => e.overkill)) continue;  // 頭割りで誰かが倒れたときだけ見る
      const hit = new Set(dmg.map((e) => e.targetID));
      const { pts, pids } = snapshotNear(run, t);  // 頭割りの瞬間に一番近い座標の記録
      const pos = new Map(pids.map((p, i) => [p, pts[i]]));
      const holders = [...new Set(events.filter((e) => e.type === "removedebuff" && e.abilityGameID === debuff && Math.abs(e.timestamp - t) <= 1500 && run.players.has(e.targetID)).map((e) => e.targetID))]
        .sort((a, b) => a - b).filter((h) => pos.has(h));
      if (!holders.length) continue;
      const near = new Map([...hit].filter((p) => pos.has(p)).map((p) => [p, holders.reduce((a, h) => (dist(pos.get(p), pos.get(h)) < dist(pos.get(p), pos.get(a)) ? h : a))]));
      const flags = [], exp = new Map(pids.map((p) => [p, [pos.get(p)[0], pos.get(p)[1], 0.8]]));
      for (const h of holders) {
        const n = [...near.values()].filter((x) => x === h).length;
        if (n >= STACK_SIZE) continue;
        const others = pids.filter((p) => !hit.has(p));
        if (!others.length) continue;
        const cen = [others.reduce((s, p) => s + pos.get(p)[0], 0) / others.length, others.reduce((s, p) => s + pos.get(p)[1], 0) / others.length];
        const spread = Math.max(...others.map((p) => dist(pos.get(p), cen)));
        const dh = dist(pos.get(h), cen);
        if (dh > STACK_FAR && spread <= STACK_GROUP) {
          exp.set(h, [cen[0], cen[1], 3.0]);
          flags.push({ pid: h, kind: "stack", dev: dh, msg: `頭割りの対象なのに、組（${others.length}人）から${dh.toFixed(1)}ヤルム離れていた（頭割りに入ったのは${n}人）` });
        } else {
          for (const p of others) {
            const d = dist(pos.get(p), pos.get(h));
            if (d > STACK_FAR) {
              exp.set(p, [pos.get(h)[0], pos.get(h)[1], 3.0]);
              flags.push({ pid: p, kind: "stack", dev: d, msg: `頭割りに入っていなかった（対象から${d.toFixed(1)}ヤルム。頭割りに入ったのは${n}人）` });
            }
          }
        }
      }
      if (flags.length) out.push({ cp: { name: STACK_NAME, occurrence: o.k, ability: null }, t, pids, pts, expected: pids.map((p) => exp.get(p)),
        type: "頭割り", flags, groupFlags: [], anchors: {}, mechLabel: `${STACK_NAME}（${o.k}回目・人数不足）` });
    }
    return out;
  }
  // 専用の判定（頭割り）が出た瞬間の、テンプレートとの比較を除く
  const dropOverlaps = (checks, special) => checks.filter((r) => !special.some((s) => Math.abs(r.t - s.t) <= SAME_MOMENT_MS));

  // ---------------------------------------------------------------- デバフの一覧（stratpos.py の mech_debuffs）
  const MECH_LIST = [["時間圧縮", new Set([40266]), 1000, 3000], ["アポカリプス", "apoc", 1000, 3000],
    ["光と闇の竜詩", new Set([40239, 40301]), 1000, 15000], ["時間結晶", new Set([40240, 40298]), 1000, 3000]];
  const MECH_HIDE = new Set([1002458, 1002459]);
  const SIGN_WINDOW_MS = 15000, SIGN_BEFORE_MS = 10000;  // 開始から15秒以内に付いた目印。開始の前10秒に同じ目印があれば前のギミックの残り
  const SIGN_NAMES = { 1: "攻撃1", 2: "攻撃2", 3: "攻撃3", 4: "攻撃4", 5: "攻撃5", 6: "拘束1", 7: "拘束2", 8: "拘束3",
    9: "禁止1", 10: "禁止2", 11: "四角", 12: "丸", 13: "バツ", 14: "三角", 15: "攻撃6", 16: "攻撃7", 17: "攻撃8" };
  function mechDebuffs(events, run) {
    const out = [];
    for (const [name, start, pre, post] of MECH_LIST) {
      let t0 = null;
      if (start === "apoc") {
        const apps = events.filter((e) => e.type === "applydebuff" && e.abilityGameID === APOC_WATER_ID && run.players.has(e.targetID) && e.duration);
        for (let i = 0; i < apps.length; i++) {
          if (apps.slice(i).filter((x) => x.timestamp - apps[i].timestamp <= APOC_BATCH_MS).length === 6) { t0 = apps[i].timestamp; break; }
        }
      } else {
        const e = events.find((x) => x.type === "cast" && start.has(x.abilityGameID));
        t0 = e ? e.timestamp : null;
      }
      if (t0 == null) continue;
      const rows = new Map(), signs = new Map(), before = new Map();
      const add = (p, v) => { if (!rows.has(p)) rows.set(p, []); rows.get(p).push(v); };
      for (const e of events) {
        if (t0 - SIGN_BEFORE_MS <= e.timestamp && e.timestamp < t0) {
          for (const side of ["source", "target"]) {
            const m = e[side + "Marker"], pid = e[side + "ID"];
            if (m && run.players.has(pid)) { if (!before.has(pid)) before.set(pid, new Set()); before.get(pid).add(m); }
          }
        }
        if (t0 <= e.timestamp && e.timestamp <= t0 + SIGN_WINDOW_MS) {
          for (const side of ["source", "target"]) {
            const m = e[side + "Marker"], pid = e[side + "ID"];
            if (m && run.players.has(pid) && !signs.has(pid)) signs.set(pid, m);
          }
        }
        if (!(t0 - pre <= e.timestamp && e.timestamp <= t0 + post)) continue;
        if (e.type === "applydebuff" && SIG_DEBUFFS.has(e.abilityGameID) && !MECH_HIDE.has(e.abilityGameID) && run.players.has(e.targetID)) {
          add(e.targetID, [e.timestamp, e.abilityGameID, e.duration ? pyRound(e.duration / 1000) : null]);
        }
      }
      if (rows.size) {
        // 付いた順（同じ秒に付いたものは、秒数の短い順）
        const cmp = (a, b) => Math.floor(a[0] / 1000) - Math.floor(b[0] / 1000) || (a[2] || 0) - (b[2] || 0) ||
          (String(a[1]) < String(b[1]) ? -1 : String(a[1]) > String(b[1]) ? 1 : 0);
        for (const v of rows.values()) v.sort(cmp);
        for (const [p, m] of [...signs]) if (before.has(p) && before.get(p).has(m)) signs.delete(p);
        out.push({ name, t: t0, rows, signs });
      }
    }
    return out;
  }

  return { makeRun, checkRun, expectedAt, fofCheck, apocCheck, towerCheck, stackCheck, dropOverlaps, mechDebuffs, openingRoles, deathNear, ROLE_NAMES, SIGN_NAMES };
})();
