"""野良主流の立ち位置チェック：学習（strat_learn.py）と照合（fru_miss.py）の共通処理。

考え方
- 「チェックポイント」＝ある技（gameID）の n 回目がプレイヤーに当たった瞬間。
- クリアログのその瞬間の8人の座標を集め、回転・左右反転・平行移動で重ね合わせて
  「担当位置（スロット）8つ」のテンプレートを作る。方式の違いは自動でクラスタ（型）に分かれる。
- 砂時計・鏡・ボスなどギミックのオブジェクトも「基準点」として一緒に重ねるので、
  オブジェクトに対する立ち位置のずれが分かる。
- 照合では、プレイヤーを担当位置に最適に割り当て（ハンガリー法）、
  ・担当位置から大きく離れていた人 →「立ち位置ずれ」
  ・普段は別ロール（タンク/ヒーラー/DPS）が立つ位置にいた人 →「担当違い」
  として出す。ログに MT/D1 などのロールは無いので、どの担当位置に入ったかは立ち位置から推定する。
"""
import math
import statistics
from collections import Counter, defaultdict

HELPER_GAME_ID = 2000000   # これ以上の gameID は見えない補助オブジェクト（基準点にしない）
OCC_GAP_MS = 1500          # 同じ技のヒットがこの間隔以内なら同じ発生とみなす
SKIP_ABILITY_NAMES = {"攻撃", "Attack"}  # オートアタックはチェックポイントにしない
FIT_ROT_STEP = 15          # 重ね合わせの初期回転の刻み（度）
TRUNC = 6.0                # 外れ値に引っ張られないよう、距離はこの値で打ち切る（ヤルム）
ANCHOR_W = 3.0             # 基準点を重ねる重み（プレイヤー1人の何倍か）
ANCHOR_AGE_MS = 2500       # 基準点はこの時間以内に座標が出ているものだけ（消えたオブジェクトを除く）
POS_MAX_AGE_MS = 3000      # プレイヤーの座標がこれより古ければ「不明」
# 回転するギミック（P3 時間圧縮の砂時計など）：見えない補助オブジェクトが同じ技を続けて撃ち、
# そのたびに向き（facing、1/100ラジアン）が一定方向に変わる。その増減の向きを回転方向とし、
# 同じ位置にある見えるオブジェクトの基準点を「gameID+」「gameID-」と回転方向つきの種類にする
ROT_GAP_MS = 2500          # 続けて撃つ間隔がこれ以内なら同じ回転
ROT_MIN_CASTS = 3          # 回転とみなすのに必要な発射数
ROT_MIN_TURN = 30          # 向きの変化の合計がこれ以上（1/100ラジアン）なら回転とみなす
ROT_NEAR = 1.0             # 補助オブジェクトと見えるオブジェクトがこの距離以内なら同じもの（ヤルム）
ROT_LEAD_MS = 10000        # 回転が始まるこの時間前から回転方向つきで扱う（誘導はビームが回り始める前）
# 回転するオブジェクトの誘導役：オブジェクトに一番近い人。その位置を、オブジェクトから見た
# 「外向き（フィールド中心→オブジェクト）」と「回転方向」の座標で学習する（1つのオブジェクトにつき、
# 回転方向ごとに1か所）。全体のテンプレートより優先して担当位置にする
ROT_BAIT_NEAR = 5.0        # オブジェクトからこの距離以内の一番近い人を誘導役とみなす（ヤルム）
ROT_BAIT_MIN_N = 10        # 学習に必要な誘導の件数
ROT_BAIT_TIGHT = 2.0       # 誘導位置のばらつき（90%点）がこれ以下なら使う（ヤルム）
ROT_BAIT_MIN_DEV = 1.5     # 誘導役のずれは、ばらつき（90%点）+ 0.5 かこの値の大きい方を超えたら「ずれ」

# 照合の閾値
MIN_DEV = 3.0              # これ未満のずれは無視（ヤルム）
SPREAD_K = 1.5             # 担当位置のばらつき（クリアの90%点）+ この値 より離れていたら「ずれ」
ROLE_MAJ = 0.85            # 担当位置に同じロールがこの割合以上で立っていれば「そのロールの位置」
ROLE_PEN = 4.0             # ロール違いの割り当てに足すコスト（ヤルム^2）
SAME_MOMENT_MS = 1000      # これ以内に当たった別の技のチェックポイントは同じ立ち位置なので1つだけ見る
GROUP_MIN = 4              # 1か所でこの人数以上ずれていたら個人のミスではなく
                           # 「パーティ全体の配置が違う」（方式の違い・全体の崩れ）として扱う

TANKS = {"Paladin", "Warrior", "DarkKnight", "Gunbreaker"}
HEALERS = {"WhiteMage", "Scholar", "Astrologian", "Sage"}
ROLE_NAMES = {"T": "タンク", "H": "ヒーラー", "D": "DPS"}


def role_type(sub):
    return "T" if sub in TANKS else "H" if sub in HEALERS else "D"


# ---------------------------------------------------------------- イベントから座標などを取り出す
class Run:
    """1プル分のデータ。events は includeResources:true で取った全イベント。"""

    def __init__(self, events, players, npcs, start=0):
        self.players = players
        self.start = start
        self.tracks = defaultdict(list)    # pid -> [(ts, x, y)]
        self.ntracks = defaultdict(list)   # (gameID, id, instance) -> [(ts, x, y)]
        self.occ = []                      # [{"a": gameID, "k": 何回目, "t": 最初のヒット時刻}]
        self.deaths = {}                   # pid -> 死亡時刻
        self.rotations = []                # [(x, y, 開始時刻, 終了時刻, +1/-1)]
        last, cnt = {}, Counter()
        helper_casts = defaultdict(list)   # (id, instance, ability) -> [(ts, x, y, facing)]
        for e in events:
            if e.get("type") == "cast" and e.get("sourceID") in npcs \
                    and (npcs[e["sourceID"]].get("gameID") or 0) >= HELPER_GAME_ID:
                r = e.get("sourceResources") or {}
                if "facing" in r and "x" in r:
                    helper_casts[(e["sourceID"], e.get("sourceInstance") or 1, e.get("abilityGameID"))].append(
                        (e["timestamp"], r["x"] / 100, r["y"] / 100, r["facing"]))
            for side in ("source", "target"):
                r, i = e.get(side + "Resources"), e.get(side + "ID")
                if not r or "x" not in r:
                    continue
                if i in players:
                    self.tracks[i].append((e["timestamp"], r["x"] / 100, r["y"] / 100))
                elif i in npcs and (npcs[i].get("gameID") or 0) < HELPER_GAME_ID:
                    key = (npcs[i]["gameID"], i, e.get(side + "Instance") or 1)
                    self.ntracks[key].append((e["timestamp"], r["x"] / 100, r["y"] / 100))
            if e.get("type") == "death" and e.get("targetID") in players:
                self.deaths.setdefault(e["targetID"], e["timestamp"])
            if e.get("type") == "damage" and e.get("targetID") in players and e.get("sourceID") not in players:
                a = e.get("abilityGameID")
                if a is None or a >= 500000:   # DoT の合算など
                    continue
                if a in last and e["timestamp"] - last[a] <= OCC_GAP_MS:
                    last[a] = e["timestamp"]
                    continue
                last[a] = e["timestamp"]
                cnt[a] += 1
                self.occ.append({"a": a, "k": cnt[a], "t": e["timestamp"]})
        for v in list(self.tracks.values()) + list(self.ntracks.values()):
            v.sort()  # 時刻→x→y の順（stratpos.js も同じ並べ方にしている）
        for casts in helper_casts.values():
            casts.sort()
            run = [casts[0]]
            for c in casts[1:] + [None]:
                if c is not None and c[0] - run[-1][0] <= ROT_GAP_MS and math.dist(c[1:3], run[-1][1:3]) < 0.5:
                    run.append(c)
                    continue
                if len(run) >= ROT_MIN_CASTS:
                    turn = sum((b[3] - a[3] + 314.16) % 628.32 - 314.16 for a, b in zip(run, run[1:]))
                    if abs(turn) >= ROT_MIN_TURN:
                        self.rotations.append((run[0][1], run[0][2], run[0][0], run[-1][0], 1 if turn > 0 else -1))
                if c is not None:
                    run = [c]

    def rotation_at(self, p, t):
        """位置 p・時刻 t の見えるオブジェクトの回転方向（+1/-1）。回転していなければ 0"""
        for x, y, t0, t1, sign in self.rotations:
            if t0 - ROT_LEAD_MS <= t <= t1 and math.dist(p, (x, y)) <= ROT_NEAR:
                return sign
        return 0

    def first_death(self):
        return min(self.deaths.values(), default=math.inf)

    def snapshot(self, t):
        """t 時点で生きていて座標が分かるプレイヤーの (座標リスト, pid リスト)"""
        pts, pids = [], []
        for pid in self.players:
            if pid in self.deaths and self.deaths[pid] <= t:
                continue
            tr = self.tracks.get(pid)
            p = pos_at(tr, t) if tr else None
            if p:
                pts.append(p)
                pids.append(pid)
        return pts, pids

    def _objects(self, t):
        for (gid, _, _), tr in self.ntracks.items():
            i = len(tr)
            while i and tr[i - 1][0] > t:
                i -= 1
            if i and t - tr[i - 1][0] <= ANCHOR_AGE_MS:
                yield str(gid), tr[i - 1][1:]

    def anchors(self, t):
        """t 時点のギミックのオブジェクト（基準点） {種類(gameID の文字列): [(x, y)]}"""
        out = defaultdict(list)
        for kind, p in self._objects(t):
            out[kind].append(p)
        return dict(out)

    def rot_anchors(self, t):
        """t 時点で回転しているオブジェクト（砂時計など） [(種類, (x, y), +1/-1)]"""
        out = []
        for kind, p in self._objects(t):
            sign = self.rotation_at(p, t)
            if sign:
                out.append((kind, p, sign))
        return out


def pos_at(track, t):
    """t 時点の座標（前後のサンプルで線形補間）。古すぎれば None"""
    lo, hi = 0, len(track)
    while lo < hi:
        m = (lo + hi) // 2
        if track[m][0] <= t:
            lo = m + 1
        else:
            hi = m
    if lo == 0:
        return None
    a = track[lo - 1]
    if t - a[0] > POS_MAX_AGE_MS:
        return None
    if lo < len(track):
        b = track[lo]
        if a[0] < b[0] and b[0] - a[0] <= 1500:
            w = (t - a[0]) / (b[0] - a[0])
            return (a[1] + (b[1] - a[1]) * w, a[2] + (b[2] - a[2]) * w)
    return (a[1], a[2])


# ---------------------------------------------------------------- 割り当て（ハンガリー法）
def hungarian(cost):
    """cost: n行 m列（n <= m）。各行に別々の列を割り当てる最小コスト。戻り値: 行→列"""
    n, m = len(cost), len(cost[0])
    INF = float("inf")
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    p, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        minv, used = [INF] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], INF, 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j], way[j] = cur, j0
                    if minv[j] < delta:
                        delta, j1 = minv[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    res = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            res[p[j] - 1] = j - 1
    return res


def _assign(obs, tmpl):
    """obs と tmpl を距離（打ち切り）で最適対応。少ない側を行にする。戻り値: [(oi, tj)]"""
    if not obs or not tmpl:
        return []
    if len(obs) <= len(tmpl):
        return list(enumerate(hungarian([[min(math.dist(a, b), TRUNC) ** 2 for b in tmpl] for a in obs])))
    asg = hungarian([[min(math.dist(a, b), TRUNC) ** 2 for b in obs] for a in tmpl])
    return [(oi, tj) for tj, oi in enumerate(asg)]


# ---------------------------------------------------------------- 重ね合わせ
CENTER = (100.0, 100.0)


def transform(pts, th, refl, tx, ty):
    cs, sn = math.cos(th), math.sin(th)
    out = []
    for x, y in pts:
        x, y = x - CENTER[0], y - CENTER[1]
        if refl:
            x = -x
        out.append((CENTER[0] + cs * x - sn * y + tx, CENTER[1] + sn * x + cs * y + ty))
    return out


def untransform(pts, th, refl, tx, ty):
    """transform の逆（テンプレート側の座標 → 実際のフィールド座標）"""
    cs, sn = math.cos(th), math.sin(th)
    out = []
    for x, y in pts:
        x, y = x - CENTER[0] - tx, y - CENTER[1] - ty
        x, y = cs * x + sn * y, -sn * x + cs * y
        if refl:
            x = -x
        out.append((CENTER[0] + x, CENTER[1] + y))
    return out


def fit(pts, tmpl, anc=None, tanc=None):
    """観測プレイヤー pts（8点以下）をテンプレート tmpl（8点）に重ねる。
    anc / tanc: 基準点 {種類: [(x, y)]}。同じ種類どうしが重なるよう重みを付ける。
    戻り値: {"assign", "res", "cost", "pcost", "aligned", "params"}"""
    anc, tanc = anc or {}, tanc or {}
    kinds = [k for k in anc if k in tanc]
    c = CENTER

    def evaluate(th, refl, tx, ty):
        q = transform(pts, th, refl, tx, ty)
        pairs = _assign(q, tmpl)
        res = {oi: math.dist(q[oi], tmpl[tj]) for oi, tj in pairs}
        cost = sum(min(r, TRUNC) ** 2 for r in res.values())
        apairs = []
        for k in kinds:
            qa = transform(anc[k], th, refl, tx, ty)
            for oi, tj in _assign(qa, tanc[k]):
                d = math.dist(qa[oi], tanc[k][tj])
                cost += ANCHOR_W * min(d, TRUNC) ** 2
                apairs.append((anc[k][oi], tanc[k][tj], d))
        return q, pairs, res, cost, apairs

    best = None
    for refl in (False, True):
        for deg in range(0, 360, FIT_ROT_STEP):
            th, tx, ty = math.radians(deg), 0.0, 0.0
            for _ in range(4):
                q, pairs, res, cost, apairs = evaluate(th, refl, tx, ty)
                W = [(pts[oi], tmpl[tj], 1.0) for oi, tj in pairs if res[oi] < TRUNC]
                W += [(a, b, ANCHOR_W) for a, b, d in apairs if d < TRUNC]
                if len(W) < 3:
                    break
                # 重み付き 2 次元 Procrustes（回転＋平行移動）
                P = [(-(a[0] - c[0]) if refl else a[0] - c[0], a[1] - c[1], w) for a, _, w in W]
                Q = [(b[0] - c[0], b[1] - c[1]) for _, b, _ in W]
                sw = sum(p[2] for p in P)
                pm = (sum(p[0] * p[2] for p in P) / sw, sum(p[1] * p[2] for p in P) / sw)
                qm = (sum(q_[0] * p[2] for p, q_ in zip(P, Q)) / sw, sum(q_[1] * p[2] for p, q_ in zip(P, Q)) / sw)
                sxx = sum(p[2] * ((p[0] - pm[0]) * (q_[0] - qm[0]) + (p[1] - pm[1]) * (q_[1] - qm[1])) for p, q_ in zip(P, Q))
                sxy = sum(p[2] * ((p[0] - pm[0]) * (q_[1] - qm[1]) - (p[1] - pm[1]) * (q_[0] - qm[0])) for p, q_ in zip(P, Q))
                th = math.atan2(sxy, sxx)
                cs, sn = math.cos(th), math.sin(th)
                tx = qm[0] - (cs * pm[0] - sn * pm[1])
                ty = qm[1] - (sn * pm[0] + cs * pm[1])
            q, pairs, res, cost, apairs = evaluate(th, refl, tx, ty)
            if best is None or cost < best["cost"]:
                asg = [0] * len(pts)
                for oi, tj in pairs:
                    asg[oi] = tj
                best = {"assign": asg, "res": [res[i] for i in range(len(pts))], "cost": cost,
                        "pcost": sum(min(r, TRUNC) ** 2 for r in res.values()),
                        "aligned": q, "params": (th, refl, tx, ty)}
    return best


def rms(fr):
    return math.sqrt(fr["pcost"] / max(1, len(fr["res"])))


# ---------------------------------------------------------------- 照合
def _tanchors(tp):
    return {str(k): [tuple(x) for x in v] for k, v in tp.get("anchors", {}).items()}


def slot_role(tp, j):
    c = tp["roles"][j] if tp.get("roles") else {}
    n = sum(c.values())
    if not n:
        return None
    r, k = max(c.items(), key=lambda kv: kv[1])
    return r if k / n >= ROLE_MAJ else None


def _match(cp, run, t, pts, pids):
    """チェックポイント cp の型（テンプレート）に t 時点の立ち位置を重ね、各人を担当位置に割り当てる。
    戻り値: (best, 各人の担当位置からのずれ, 各人の担当位置 [(x, y, 範囲の半径)])"""
    anc = run.anchors(t)
    roles = [role_type(run.players[p]["subType"]) for p in pids]
    best = None
    for ti, tp in enumerate(cp["templates"]):
        slots = [tuple(s) for s in tp["slots"]]
        fr = fit(pts, slots, anc, _tanchors(tp))
        # ロールも考慮して割り当て直す（位置がほぼ同じなら、普段そのロールが立つ担当位置を優先）
        sr = [slot_role(tp, j) for j in range(len(slots))]
        cost = [[min(math.dist(a, b), TRUNC) ** 2 + (ROLE_PEN if sr[j] and sr[j] != roles[i] else 0)
                 for j, b in enumerate(slots)] for i, a in enumerate(fr["aligned"])]
        asg = hungarian(cost)
        tot = sum(cost[i][j] for i, j in enumerate(asg))
        if best is None or tot < best["tot"]:
            best = {"tot": tot, "fr": fr, "asg": asg, "tp": tp, "ti": ti, "sr": sr, "slots": slots}
    fr, asg = best["fr"], best["asg"]
    res = [math.dist(fr["aligned"][i], best["slots"][j]) for i, j in enumerate(asg)]
    # 各人の担当位置（実座標）と、その担当位置でクリアの人の9割が立っていた範囲（半径）
    xy = untransform([best["slots"][j] for j in asg], *fr["params"])
    expected = [(x, y, max(RANGE_MIN, best["tp"]["p90"][j])) for (x, y), j in zip(xy, asg)]
    return best, res, expected


RANGE_MIN = 0.8           # 図の点線の〇（クリアの人の9割が立っていた範囲）の最小半径（ヤルム）
EXPECTED_NEAR_MS = 1500   # 立ち位置図の時刻からこの範囲に学習済みのギミックがあれば担当位置を重ねる


def _local_frame(a, sign):
    """回転するオブジェクト a から見た座標軸：u=外向き（中心→a）、v=回転方向に90°"""
    dx, dy = a[0] - CENTER[0], a[1] - CENTER[1]
    n = math.hypot(dx, dy) or 1.0
    u = (dx / n, dy / n)
    v = (-u[1] * sign, u[0] * sign)
    return u, v


def _rot_baits(cp, run, t, pts, pids):
    """回転するオブジェクトの誘導役（一番近い人）と、学習済みの誘導位置。
    戻り値: [(誘導役の番号 i, 誘導位置 (x, y, 範囲の半径), ずれ, 許容)]"""
    rb = cp.get("rot_bait") or {}
    out = []
    for kind, a, sign in run.rot_anchors(t):
        if kind not in rb or not pts:
            continue
        i = min(range(len(pts)), key=lambda k: math.dist(pts[k], a))
        if math.dist(pts[i], a) > ROT_BAIT_NEAR:
            continue
        (lu, lv), r = rb[kind]["offset"], rb[kind]["p90"]
        u, v = _local_frame(a, sign)
        spot = (a[0] + lu * u[0] + lv * v[0], a[1] + lu * u[1] + lv * v[1])
        out.append((i, (spot[0], spot[1], max(RANGE_MIN, r)), math.dist(pts[i], spot), max(ROT_BAIT_MIN_DEV, r + 0.5)))
    return out


def expected_at(templates, run, t):
    """時刻 t の立ち位置図に重ねる「野良主流の担当位置（クリアログの中央値）」。
    t の近くで当たった学習済みのギミックがあれば {pid: (x, y, 範囲の半径)} を返す（最初の死亡より後でもよい）。"""
    occ = {(o["a"], o["k"]): o["t"] for o in run.occ}
    near = [(abs(occ[(cp["ability"], cp["occurrence"])] - t), cp) for cp in templates["checkpoints"]
            if (cp["ability"], cp["occurrence"]) in occ
            and abs(occ[(cp["ability"], cp["occurrence"])] - t) <= EXPECTED_NEAR_MS]
    if not near:
        return None
    cp = min(near, key=lambda x: x[0])[1]
    tc = occ[(cp["ability"], cp["occurrence"])]
    pts, pids = run.snapshot(tc)
    if len(pts) < 3:
        return None
    _, _, expected = _match(cp, run, tc, pts, pids)
    for i, spot, _, _ in _rot_baits(cp, run, tc, pts, pids):
        expected[i] = spot   # 回転するオブジェクトの誘導役は、回転方向に合った誘導位置にする
    return dict(zip(pids, expected))


def check_run(templates, run):
    """プル1つをテンプレートと照合する。最初の死亡より後のチェックポイントは見ない。
    戻り値: [{"cp", "t", "pids", "pts", "expected"(各人の担当位置 (x, y, 範囲の半径)), "flags": [...],
             "group_flags": [...]（GROUP_MIN 人以上ずれていたときはこちらに入れ、flags は空）}]"""
    out = []
    occ = {(o["a"], o["k"]): o["t"] for o in run.occ}
    fd = run.first_death()
    seen = []  # 比べた時刻（同じ瞬間の別の技で二重に数えないため）
    for cp in templates["checkpoints"]:
        t = occ.get((cp["ability"], cp["occurrence"]))
        if t is None or t > fd or any(abs(t - s) <= SAME_MOMENT_MS for s in seen):
            continue
        pts, pids = run.snapshot(t)
        if len(pts) < 6:
            continue
        seen.append(t)
        anc = run.anchors(t)
        roles = [role_type(run.players[p]["subType"]) for p in pids]
        best, res, expected = _match(cp, run, t, pts, pids)
        tp, asg = best["tp"], best["asg"]
        flags = []
        baits = {i: (spot, dev, lim) for i, spot, dev, lim in _rot_baits(cp, run, t, pts, pids)}
        for i, j in enumerate(asg):
            if i in baits:
                # 回転するオブジェクトの誘導役は、回転方向に合った誘導位置と比べる
                spot, dev, lim = baits[i]
                expected[i] = spot
                if dev > lim:
                    flags.append({"pid": pids[i], "kind": "bait", "dev": dev, "lim": lim})
                continue
            lim = max(MIN_DEV, tp["p90"][j] + SPREAD_K)
            if res[i] > lim:
                flags.append({"pid": pids[i], "kind": "pos", "dev": res[i], "lim": lim})
            elif best["sr"][j] and best["sr"][j] != roles[i]:
                flags.append({"pid": pids[i], "kind": "role", "slot_role": best["sr"][j], "dev": res[i]})
        group = len(flags) >= GROUP_MIN
        out.append({"cp": cp, "t": t, "pids": pids, "pts": pts, "expected": expected,
                    "type": best["ti"] + 1, "flags": [] if group else flags,
                    "group_flags": flags if group else [], "anchors": anc})
    return out


# ---------------------------------------------------------------- 学習
CLUSTER_RMS = 2.5     # 重ね合わせ後の平均ずれがこれ以下なら同じ型（方式）とみなす（ヤルム）
MIN_SUPPORT = 3       # 型にするのに必要なクリア数
MIN_COVER = 0.6       # 全クリアのこの割合以上で出てくるチェックポイントだけ使う
TIGHT = 2.0           # 担当位置のばらつき（中央値）がこれ以下の型だけ使う


def _cluster(samples):
    n = len(samples)
    D = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            # 片方向だけ（件数が多いと時間がかかるため。逆向きとの差は小さい）
            D[i][j] = D[j][i] = rms(fit(samples[i]["pts"], samples[j]["pts"], samples[i]["anc"], samples[j]["anc"]))
    groups = [[i] for i in range(n)]
    while True:
        best = None
        for x in range(len(groups)):
            for y in range(x + 1, len(groups)):
                d = statistics.mean(D[i][j] for i in groups[x] for j in groups[y])
                if best is None or d < best[0]:
                    best = (d, x, y)
        if best is None or best[0] > CLUSTER_RMS:
            return groups, D
        groups[best[1]] += groups.pop(best[2])


def _build_template(members, D, samples):
    med = min(members, key=lambda i: sum(D[i][j] for j in members))
    tmpl = list(samples[med]["pts"])
    kinds = {}  # 基準点：メンバーの大半に同じ数だけ出てくる種類だけ使う
    for k, v in samples[med]["anc"].items():
        if sum(1 for i in members if len(samples[i]["anc"].get(k, [])) == len(v)) >= 0.8 * len(members):
            kinds[k] = list(v)

    def avg(a, old):
        # 担当位置・基準点はクリアの座標の中央値（外れた人に引っ張られないように）
        return (statistics.median(p[0] for p in a), statistics.median(p[1] for p in a)) if a else old

    for _ in range(3):
        acc = [[] for _ in tmpl]
        aacc = {k: [[] for _ in v] for k, v in kinds.items()}
        for i in members:
            fr = fit(samples[i]["pts"], tmpl, samples[i]["anc"], kinds)
            for oi, tj in enumerate(fr["assign"]):
                acc[tj].append(fr["aligned"][oi])
            for k, v in kinds.items():
                qa = transform(samples[i]["anc"].get(k, []), *fr["params"])
                for oi, tj in _assign(qa, v):
                    aacc[k][tj].append(qa[oi])
        tmpl = [avg(a, tmpl[k]) for k, a in enumerate(acc)]
        kinds = {k: [avg(a, v[j]) for j, a in enumerate(aacc[k])] for k, v in kinds.items()}
    spread = [[] for _ in tmpl]
    roles = [Counter() for _ in tmpl]
    for i in members:
        fr = fit(samples[i]["pts"], tmpl, samples[i]["anc"], kinds)
        for oi, tj in enumerate(fr["assign"]):
            spread[tj].append(fr["res"][oi])
            roles[tj][samples[i]["roles"][oi]] += 1
    r2 = lambda v: round(v, 2)
    return {
        "n": len(members),
        "slots": [[r2(x), r2(y)] for x, y in tmpl],
        "spread": [r2(statistics.median(s)) if s else 99 for s in spread],
        "p90": [r2(sorted(s)[int(0.9 * (len(s) - 1))]) if s else 99 for s in spread],
        "anchors": {str(k): [[r2(x), r2(y)] for x, y in v] for k, v in kinds.items()},
        "roles": [dict(c) for c in roles],
    }


def learn_checkpoint(key, hits, runs, names):
    """key=(gameID, 何回目), hits=[(runの番号, 時刻)]。戻り値: (チェックポイント or None, ログ1行)"""
    (a, k) = key
    samples = []
    for ri, t in hits:
        r = runs[ri]
        pts, pids = r.snapshot(t)
        if len(pts) == 8:
            samples.append({"pts": pts, "anc": r.anchors(t),
                            "roles": [role_type(r.players[p]["subType"]) for p in pids]})
    name = names.get(a, str(a))
    if len(samples) < MIN_SUPPORT:
        return None, f"{name}#{k}: クリアのデータ不足"
    rot_bait, rot_log = _learn_rot_bait(hits, runs)
    groups, D = _cluster(samples)
    tmpls = [_build_template(g, D, samples) for g in sorted(groups, key=len, reverse=True) if len(g) >= MIN_SUPPORT]
    tight = [t for t in tmpls if statistics.median(t["spread"]) <= TIGHT]
    rel = statistics.median(t - runs[ri].start for ri, t in hits) / 1000
    log = (f"{rel:7.1f}s {name}#{k} クリア{len(samples)}件 型=" +
           (", ".join(f"{t['n']}件(ばらつき{statistics.median(t['spread']):.1f}y)" for t in tmpls) or "なし") +
           ("" if tight else " → 不採用"))
    if not tight:
        return None, log
    cp = {"ability": a, "occurrence": k, "name": name, "time": round(rel, 1), "templates": tight}
    if rot_bait:
        cp["rot_bait"] = rot_bait
    return cp, log + rot_log


def _learn_rot_bait(hits, runs):
    """回転するオブジェクトの誘導役の位置を、オブジェクトから見た座標（外向き・回転方向）で集める"""
    offs = defaultdict(list)
    for ri, t in hits:
        r = runs[ri]
        pts, _ = r.snapshot(t)
        for kind, a, sign in r.rot_anchors(t):
            if not pts:
                continue
            p = min(pts, key=lambda q: math.dist(q, a))
            if math.dist(p, a) > ROT_BAIT_NEAR:
                continue
            u, v = _local_frame(a, sign)
            d = (p[0] - a[0], p[1] - a[1])
            offs[kind].append((d[0] * u[0] + d[1] * u[1], d[0] * v[0] + d[1] * v[1]))
    out, log = {}, ""
    for kind, v in offs.items():
        m = (statistics.median(x for x, _ in v), statistics.median(y for _, y in v))  # 誘導位置も中央値
        dev = sorted(math.dist(x, m) for x in v)
        p90 = dev[int(0.9 * (len(dev) - 1))]
        ok = len(v) >= ROT_BAIT_MIN_N and p90 <= ROT_BAIT_TIGHT
        log += f" ／ 回転する{kind}の誘導位置 {len(v)}件 外向き{m[0]:+.1f}y 回転方向{m[1]:+.1f}y ばらつき{p90:.1f}y" + ("" if ok else "（不採用）")
        if ok:
            out[kind] = {"offset": [round(m[0], 2), round(m[1], 2)], "p90": round(p90, 2), "n": len(v)}
    return out, log


def checkpoint_keys(runs, names):
    """全クリアの MIN_COVER 以上に出てくる (gameID, 何回目) と、そのヒット時刻"""
    keys = defaultdict(list)
    for ri, r in enumerate(runs):
        for o in r.occ:
            keys[(o["a"], o["k"])].append((ri, o["t"]))
    items = [(k, v) for k, v in keys.items()
             if names.get(k[0]) not in SKIP_ABILITY_NAMES and len(v) >= MIN_COVER * len(runs)]
    items.sort(key=lambda kv: statistics.median(t - runs[ri].start for ri, t in kv[1]))
    return items
