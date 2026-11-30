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
BAIT_SIG_RATE = 0.9        # このデバフの人がクリアのこの割合以上で誘導していたら「必ず誘導する役」
BAIT_SIG_MIN_N = 10        # その学習に必要な件数
BAIT_SPOT_NEAR = 3.0       # 誘導されなかった砂時計の誘導位置からこの距離以内に割り当てられた人の「ずれ」は出さない
ROT_BAIT_MIN_DEV = 1.5     # 誘導役のずれは、ばらつき（90%点）+ 0.5 かこの値の大きい方を超えたら「ずれ」

# 照合の閾値
MIN_DEV = 3.0              # これ未満のずれは無視（ヤルム）
SPREAD_K = 1.5             # 担当位置のばらつき（クリアの90%点）+ この値 より離れていたら「ずれ」
ROLE_MAJ = 0.85            # 担当位置に同じロールがこの割合以上で立っていれば「そのロールの位置」
ROLE_PEN = 4.0             # ロール違いの割り当てに足すコスト（ヤルム^2）
SAME_MOMENT_MS = 1000      # これ以内に当たった別の技のチェックポイントは同じ立ち位置なので1つだけ見る
GROUP_MIN = 4              # 1か所でこの人数以上ずれていたら個人のミスではなく
                           # 「パーティ全体の配置が違う」（方式の違い・全体の崩れ）として扱う

# デバフで担当位置が決まるギミック：その瞬間についていたギミックのデバフを担当位置ごとに学習し、
# 普段そのデバフの人が立つ位置に、別のデバフの人がいたら「デバフ違い」とする
SIG_DEBUFFS = {
    1004157, 1004158, 1004159,                     # P2 光の暴走：無尽光の鎖・無尽光の呪縛・重光の兆し
    1002454, 1002455, 1002456, 1002458, 1002459,   # P3 時間圧縮・アポカリプス：ダークホーリー・ダークファイガ・
    1002460, 1002461, 1002462, 1002464,            #   シャドウアイ・99A・99B・ダークエラプション・ダークウォタガ・
    1002452,                                       #   ダークブリザガ・リターン（ディレイスペル／本体）
    1002253, 1002255, 1004160, 1004161,            # P4 光と闇の竜詩：光の鎖・光の呪縛・巫女の戒め【光】【闇】
    1003263, 1003264, 1004174, 1002463, 1004208,   # P4 時間結晶：聖竜の爪・聖竜の牙・クワイタス・ダークエアロガ・リターン
}
DEATH_PRE_MS = 500         # only_deaths：ギミックが当たったこの時間前から
DEATH_POST_MS = 3000       #   この時間後までに死亡があれば「死亡が発生したギミック」
SIG_DEATH_LEAD_MS = 1000   # only_deaths：デバフはギミックと致命打の早い方のこの時間前で見る
OVERKILL_NEAR_MS = 1500    # only_deaths：ギミックの前後この時間以内に致命打があれば、その瞬間の立ち位置で比べる
HM_WINDOW_MS = 25000       # 頭上マーカーは、ついてからこの時間を「ついている」とみなす（ログに消えた記録が無い）
SIG_LEAD_MS = 500          # この時間前についていたデバフで見る（解決と同時に消えるデバフのため）
SIG_MAJ = 0.9              # 担当位置のクリアの人のこの割合以上が持っていた（持っていなかった）デバフを条件にする
SIG_MIN_N = 5              # デバフの条件を作るのに必要なクリア数
SIG_PEN = 4.0              # デバフ違いの割り当てに足すコスト（ヤルム^2）


def sig_key(e):
    """デバフの種類：同じデバフでも長さ（秒）で処理が変わるので「gameID@秒」で分ける"""
    dur = e.get("duration")
    return f"{e['abilityGameID']}@{round(dur / 1000)}" if dur else str(e["abilityGameID"])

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
        self.debuffs = defaultdict(list)   # pid -> [[デバフの種類, つく時刻, 消える時刻]]（SIG_DEBUFFS のみ）
        self.overkills = []                # プレイヤーに致命打（オーバーキル）が当たった時刻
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
            if e.get("type") == "headmarker":
                # 頭上マーカー：ついた人は sourceID（targetID は -1）。種類は「hm番号」
                pid = e.get("targetID") if e.get("targetID") in players else e.get("sourceID")
                if pid in players:
                    self.debuffs[pid].append([f"hm{e.get('markerID')}", e["timestamp"], e["timestamp"] + HM_WINDOW_MS, None])
            if e.get("type") in ("applydebuff", "removedebuff") and e.get("abilityGameID") in SIG_DEBUFFS \
                    and e.get("targetID") in players:
                lst = self.debuffs[e["targetID"]]
                if e["type"] == "applydebuff":
                    lst.append([sig_key(e), e["timestamp"], math.inf, e["abilityGameID"]])
                else:
                    for d in reversed(lst):
                        if d[3] == e["abilityGameID"] and d[2] == math.inf:
                            d[2] = e["timestamp"]
                            break
            if e.get("type") == "damage" and e.get("targetID") in players and e.get("sourceID") not in players:
                if e.get("overkill"):
                    self.overkills.append(e["timestamp"])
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

    def debuffs_at(self, pid, t):
        """t の少し前（SIG_LEAD_MS）についていたギミックのデバフ（種類の文字列の集合）"""
        t -= SIG_LEAD_MS
        return {d for d, t0, t1, _ in self.debuffs.get(pid, ()) if t0 <= t < t1}

    def death_near(self, t):
        """t のギミックで倒れた人がいるか（当たった少し前から DEATH_POST_MS 後までに死亡）"""
        return any(t - DEATH_PRE_MS <= d <= t + DEATH_POST_MS for d in self.deaths.values())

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

    def snapshot_near(self, t):
        """t の瞬間の立ち位置（一番近い記録。t より前に倒れた人は除く）"""
        pts, pids = [], []
        for pid in self.players:
            if pid in self.deaths and self.deaths[pid] < t:
                continue
            tr = self.tracks.get(pid)
            p = pos_near(tr, t) if tr else None
            if p:
                pts.append(p)
                pids.append(pid)
        return pts, pids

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


NEAR_BEFORE_MS = 1000      # pos_near：この時間前から
NEAR_AFTER_MS = 300        #   この時間後までの記録のうち、一番近いものを使う


def pos_near(track, t):
    """t に一番近い座標の記録（t の NEAR_BEFORE_MS 前〜 NEAR_AFTER_MS 後）。
    座標はイベントがあったときしか記録されないので、直前の記録が古いときは直後の記録のほうが実際に近い"""
    best = None
    for ts, x, y in track:
        if ts < t - NEAR_BEFORE_MS:
            continue
        if ts > t + NEAR_AFTER_MS:
            break
        if best is None or abs(ts - t) < abs(best[0] - t):
            best = (ts, x, y)
    return best[1:] if best else pos_at(track, t)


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


def slot_sig(tp, j):
    """担当位置 j のデバフの条件 (持っているはずのデバフ, 持っていないはずのデバフ)。
    クリアで担当位置ごとに分かれていたデバフだけを使う（全員についていたものは除く）"""
    sigs = tp.get("debuffs")
    if not sigs or tp["n"] < SIG_MIN_N:
        return set(), set()
    n = tp["n"]
    rate = lambda k, d: sigs[k].get(d, 0) / n
    ids = {d for c in sigs for d in c}
    have = {d for d in ids if rate(j, d) >= SIG_MAJ and any(rate(k, d) <= 1 - SIG_MAJ for k in range(len(sigs)))}
    lack = {d for d in ids if rate(j, d) <= 1 - SIG_MAJ and any(rate(k, d) >= SIG_MAJ for k in range(len(sigs)))}
    return have, lack


def sig_ok(rule, own):
    have, lack = rule
    return have <= own and not (lack & own)


def _match(cp, run, t, pts, pids, sig_t=None):
    """チェックポイント cp の型（テンプレート）に t 時点の立ち位置を重ね、各人を担当位置に割り当てる。
    戻り値: (best, 各人の担当位置からのずれ, 各人の担当位置 [(x, y, 範囲の半径)])"""
    anc = run.anchors(t)
    roles = [role_type(run.players[p]["subType"]) for p in pids]
    own = [run.debuffs_at(p, t if sig_t is None else sig_t) for p in pids]   # デバフはギミックの時刻で見る
    best = None
    for ti, tp in enumerate(cp["templates"]):
        slots = [tuple(s) for s in tp["slots"]]
        fr = fit(pts, slots, anc, _tanchors(tp))
        # ロールも考慮して割り当て直す（位置がほぼ同じなら、普段そのロールが立つ担当位置を優先）
        sr = [slot_role(tp, j) for j in range(len(slots))]
        ss = [slot_sig(tp, j) for j in range(len(slots))]
        cost = [[min(math.dist(a, b), TRUNC) ** 2 + (ROLE_PEN if sr[j] and sr[j] != roles[i] else 0)
                 + (0 if sig_ok(ss[j], own[i]) else SIG_PEN)
                 for j, b in enumerate(slots)] for i, a in enumerate(fr["aligned"])]
        asg = hungarian(cost)
        tot = sum(cost[i][j] for i, j in enumerate(asg))
        if best is None or tot < best["tot"]:
            best = {"tot": tot, "fr": fr, "asg": asg, "tp": tp, "ti": ti, "sr": sr, "ss": ss, "slots": slots, "own": own}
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


def bait_sig(run, pids, t):
    """誘導役の判定に使うデバフの組（全員についているデバフは除く）。{pid: "a+b+…"}"""
    own = {p: run.debuffs_at(p, t) for p in pids}
    common = set.intersection(*own.values()) if own else set()
    return {p: "+".join(sorted(d - common)) for p, d in own.items()}


def _unbaited(cp, run, t, pts):
    """誘導されなかった回転するオブジェクトの誘導位置 [(x, y, 範囲の半径)]"""
    rb = cp.get("rot_bait") or {}
    out = []
    for kind, a, sign in run.rot_anchors(t):
        if kind not in rb or any(math.dist(p, a) <= ROT_BAIT_NEAR for p in pts):
            continue
        (lu, lv), r = rb[kind]["offset"], rb[kind]["p90"]
        u, v = _local_frame(a, sign)
        out.append((a[0] + lu * u[0] + lv * v[0], a[1] + lu * u[1] + lv * v[1], max(RANGE_MIN, r)))
    return out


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


# 専用の判定（fof_check など）で見るので、テンプレートとの比較からは外す技
# シンソイルセヴァーの解決：シンブレイズ・シンボルト・バウショック
TEMPLATE_SKIP_IDS = {40156, 40142, 40143}


def check_run(templates, run, only_deaths=False):
    """プル1つをテンプレートと照合する。最初の死亡より後のチェックポイントは見ない。
    only_deaths=True なら、死亡が発生したギミック（death_near）だけを見る（最初の死亡より後も。
    倒れた人も含めるため、立ち位置は当たる直前の座標で見る）。
    戻り値: [{"cp", "t", "pids", "pts", "expected"(各人の担当位置 (x, y, 範囲の半径)), "flags": [...],
             "group_flags": [...]（GROUP_MIN 人以上ずれていたときはこちらに入れ、flags は空）}]"""
    out = []
    occ = {(o["a"], o["k"]): o["t"] for o in run.occ}
    fd = run.first_death()
    seen = []  # 比べた時刻（同じ瞬間の別の技で二重に数えないため）
    for cp in templates["checkpoints"]:
        if cp["ability"] in TEMPLATE_SKIP_IDS:   # 専用の判定があるギミック
            continue
        t = occ.get((cp["ability"], cp["occurrence"]))
        if t is None or any(abs(t - s) <= SAME_MOMENT_MS for s in seen):
            continue
        if (not run.death_near(t)) if only_deaths else t > fd:
            continue
        ts = t
        if only_deaths:
            # 倒れた人も含めるため直前の座標で見る。前後 OVERKILL_NEAR_MS に致命打があれば、その瞬間の立ち位置で比べる
            ok = [k for k in run.overkills if abs(k - t) <= OVERKILL_NEAR_MS]
            ts = (min(ok) if ok else t) - 1
        # 死亡が発生したギミックは、その瞬間に一番近い座標の記録で見る（直前の記録が古いことがあるため）
        pts, pids = run.snapshot_near(ts + 1) if only_deaths else run.snapshot(ts)
        if len(pts) < 6:
            continue
        seen.append(t)
        anc = run.anchors(ts)
        roles = [role_type(run.players[p]["subType"]) for p in pids]
        # デバフはギミックの時刻で見る。死亡が発生したギミックは、失敗でデバフが先に消えることがあるので、
        # ギミックと致命打の早い方の SIG_DEATH_LEAD_MS 前で見る
        sig_t = min(t, ts + 1) - SIG_DEATH_LEAD_MS if only_deaths else t
        best, res, expected = _match(cp, run, ts, pts, pids, sig_t=sig_t)
        tp, asg = best["tp"], best["asg"]
        flags = []
        baits = {i: (spot, dev, lim) for i, spot, dev, lim in _rot_baits(cp, run, ts, pts, pids)}
        sigfix = _sig_reassign(best)
        for i, j in enumerate(asg):
            if i in sigfix and i not in baits:
                # デバフで担当位置が決まるのに、別のデバフの人の位置にいた：自分のデバフの担当位置と比べる
                j2, d2, partner = sigfix[i]
                expected[i] = (*untransform([best["slots"][j2]], *best["fr"]["params"])[0], max(RANGE_MIN, tp["p90"][j2]))
                lim = max(MIN_DEV, tp["p90"][j2] + SPREAD_K)
                if d2 > lim:
                    names = cp.get("debuff_names", {})
                    have_own, have_here = best["ss"][j2][0], best["ss"][j][0]
                    nm = lambda ds: "・".join(f"「{names.get(d, d)}」" for d in sorted(ds)
                                              if not str(names.get(d, "")).startswith("Unknown"))
                    msg = (f"自分のデバフ（{nm(have_own)}）の担当位置から {d2:.1f} ヤルム離れていた"
                           + (f"（普段は{nm(have_here)}の人が立つ位置にいた）" if have_here else ""))
                    flags.append({"pid": pids[i], "kind": "debuff", "dev": d2, "lim": lim, "msg": msg,
                                  "swap": pids[partner] if partner is not None else None})
                continue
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
            elif not sig_ok(best["ss"][j], best["own"][i]):
                flags.append({"pid": pids[i], "kind": "debuff", "dev": res[i],
                              "msg": sig_msg(cp, best["ss"][j], best["own"][i], best["ss"])})
            elif best["sr"][j] and best["sr"][j] != roles[i]:
                flags.append({"pid": pids[i], "kind": "role", "slot_role": best["sr"][j], "dev": res[i]})
        # 必ず誘導するデバフの人が誘導せず、誘導されなかった砂時計があれば、その人を出す
        # （その誘導位置に割り当てられた別の人の「ずれ」は出さない）
        bs = cp.get("bait_sigs") or {}
        spots = _unbaited(cp, run, ts, pts) if bs else []
        if spots:
            sig = bait_sig(run, pids, sig_t)
            miss = [i for i, p in enumerate(pids) if sig[p] in bs and i not in baits]
            for i in miss:
                sp = min(spots, key=lambda q: math.dist(pts[i], q[:2]))
                flags = [f for f in flags if not (f["kind"] == "pos" and math.dist(expected[pids.index(f["pid"])][:2], sp[:2]) <= BAIT_SPOT_NEAR)]
                expected[i] = sp
                flags = [f for f in flags if f["pid"] != pids[i]]
                flags.append({"pid": pids[i], "kind": "bait", "dev": math.dist(pts[i], sp[:2]), "lim": sp[2],
                              "msg": f"{bs[sig[pids[i]]]}の人は砂時計を誘導するはずが、誘導していなかった"
                                     f"（誘導位置から {math.dist(pts[i], sp[:2]):.1f} ヤルム）"})
        group = len(flags) >= GROUP_MIN
        out.append({"cp": cp, "t": ts + 1 if only_deaths else t, "pids": pids, "pts": pts, "expected": expected,
                    "type": best["ti"] + 1, "flags": [] if group else flags,
                    "group_flags": flags if group else [], "anchors": anc})
    return out


def _sig_reassign(best):
    """位置で割り当てた担当位置がデバフに合わない人について、デバフに合う担当位置に割り当て直す。
    戻り値: {人の番号: (デバフに合う担当位置, そこからのずれ, 場所が入れ替わっていた相手の番号 or None)}"""
    ss, own, asg = best["ss"], best["own"], best["asg"]
    bad = [i for i, j in enumerate(asg) if not sig_ok(ss[j], own[i])]
    if not bad:
        return {}
    al, slots = best["fr"]["aligned"], best["slots"]
    # 割り当て直すのはデバフが合わない人だけ。使える担当位置は、その人たちの位置と空いている位置
    avail = [asg[i] for i in bad] + [j for j in range(len(slots)) if j not in asg]
    # デバフに合わない位置は使わない。自分のデバフが条件になっている位置（その人が立つと決まっている位置）を優先する
    cost = [[math.dist(al[i], slots[j]) ** 2 + (0 if sig_ok(ss[j], own[i]) else 1e6) - 1e4 * len(ss[j][0] & own[i])
             for j in avail] for i in bad]
    sel = hungarian(cost)
    new = {i: avail[c] for i, c in zip(bad, sel)}
    out = {}
    for i, j2 in new.items():
        if not sig_ok(ss[j2], own[i]):
            continue
        partner = next((k for k in bad if k != i and asg[k] == j2 and new.get(k) == asg[i]), None)
        out[i] = (j2, math.dist(al[i], slots[j2]), partner)
    return out


def sig_msg(cp, rule, own, rules):
    names = cp.get("debuff_names", {})

    def nm(ds):
        # 名前の無いデバフ（Unknown_…）は、ほかに名前のあるデバフがあれば出さない
        ds = sorted(ds)
        named = [d for d in ds if not str(names.get(d, "")).startswith("Unknown")]
        return "・".join(f"「{names.get(d, d)}」" for d in (named or ds))

    have, lack = rule
    want = f"{nm(have)}の人" if have else f"{nm(lack & own)}がない人"
    mine = own & {d for h, l in rules for d in h | l}   # 担当位置の違いに関係するデバフだけ出す
    return f"普段は{want}が立つ位置にいた（本人のデバフ：{nm(mine) if mine else 'なし'}）"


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
    sigs = [Counter() for _ in tmpl]
    for i in members:
        fr = fit(samples[i]["pts"], tmpl, samples[i]["anc"], kinds)
        for oi, tj in enumerate(fr["assign"]):
            spread[tj].append(fr["res"][oi])
            roles[tj][samples[i]["roles"][oi]] += 1
            for d in samples[i]["debuffs"][oi]:
                sigs[tj][d] += 1
    r2 = lambda v: round(v, 2)
    return {
        "n": len(members),
        "slots": [[r2(x), r2(y)] for x, y in tmpl],
        "spread": [r2(statistics.median(s)) if s else 99 for s in spread],
        "p90": [r2(sorted(s)[int(0.9 * (len(s) - 1))]) if s else 99 for s in spread],
        "anchors": {str(k): [[r2(x), r2(y)] for x, y in v] for k, v in kinds.items()},
        "roles": [dict(c) for c in roles],
        **({"debuffs": [dict(c) for c in sigs]} if any(sigs) else {}),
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
                            "roles": [role_type(r.players[p]["subType"]) for p in pids],
                            "debuffs": [sorted(r.debuffs_at(p, t)) for p in pids]})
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
    ds = {d for tp in tight for c in tp.get("debuffs", []) for d in c}
    if ds:
        base = lambda d: int(d.split("@")[0])
        multi = Counter(base(d) for d in ds if not d.startswith("hm"))
        cp["debuff_names"] = {d: f"頭上マーカー{d[2:]}" if d.startswith("hm") else
                              names.get(base(d), d) + (f"（{d.split('@')[1]}秒）" if multi[base(d)] > 1 and "@" in d else "")
                              for d in sorted(ds)}
    if rot_bait:
        cp["rot_bait"] = rot_bait
        bs = _learn_bait_sigs(hits, runs, names)
        if bs:
            cp["bait_sigs"] = bs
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


def _learn_bait_sigs(hits, runs, names):
    """回転するオブジェクトを「必ず誘導する」デバフの組 {"a+b": "表示名"}（そのデバフの人が BAIT_SIG_RATE 以上で誘導）"""
    tot, bait = Counter(), Counter()
    for ri, t in hits:
        r = runs[ri]
        pts, pids = r.snapshot(t)
        if len(pts) != 8:
            continue
        sig = bait_sig(r, pids, t)
        baiters = set()
        for _, a, _ in r.rot_anchors(t):
            i = min(range(len(pts)), key=lambda k: math.dist(pts[k], a))
            if math.dist(pts[i], a) <= ROT_BAIT_NEAR:
                baiters.add(pids[i])
        for p in pids:
            if sig[p]:
                tot[sig[p]] += 1
                bait[sig[p]] += p in baiters
    out = {}
    for k, n in tot.items():
        if n >= BAIT_SIG_MIN_N and bait[k] / n >= BAIT_SIG_RATE:
            ids = k.split("+")
            base = lambda d: int(d.split("@")[0])
            nm = [names.get(base(d), d) for d in ids]
            named = [x for x in nm if not str(x).startswith("Unknown")] or nm
            out[k] = "・".join(f"「{x}」" for x in named)
    return out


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


# ---------------------------------------------------------------- ギミック別：シンソイルセヴァー（P1）
# 4人に順番に線（マーキング）がつき、1本ずつ解決する。クリアログ40件から分かった野良主流の処理：
#   ・線の人：1本目・3本目は西、2本目・4本目は東で処理（色に関係なく）
#   ・火（シンブレイズ）：同じ側の4人が線の人に集まる
#   ・雷（シンボルト）：同じ側の無色2人が線の人の真北・真南に約2ヤルムずつ離れて立つ
#   ・無色の4人：優先順位（FOF_PRIORITY）の上位2人が西、下位2人が東
FOF_CAST_IDS = {40137, 40140}      # シンソイルセヴァー（詠唱）
FOF_MARK_ID = 1001051              # マーキング（線がついた人のデバフ）
FOF_FIRE_IDS = {40156}             # シンブレイズ（火の線の解決）
FOF_BOLT_IDS = {40142}             # シンボルト（雷の線の解決）
FOF_AUTO_IDS = {40116}             # P1 ボスのオートアタック（MT の判定に使う）
FOF_PRIORITY = ["H1", "H2", "MT", "ST", "D1", "D2", "D3", "D4"]
# 開幕の散開からロールを決められなかったとき（推定）は、MT/ST と近接2人（D1/D2）を区別しきれないので、
# 同じ組の2人が西と東の境目になったときは、どちらが西でもよいことにする
FOF_SAME_RANK = {"MT": "T", "ST": "T", "D1": "D12", "D2": "D12"}

# 担当ロール（MT/ST/H1/H2/D1〜D4）は、P1 開幕のサイクロニックブレイク1回目の散開の方角で決める。
# クリアログ40件で、全員がこの方角に立っていた（MT 北・D4 北東・H2 東・D2 南東・ST 南・D1 南西・H1 西・D3 北西）
OPENING_KEY = (40145, 1)   # サイクロニックブレイク#1
OPENING_SLOTS = {"MT": 0, "D4": 45, "H2": 90, "D2": 135, "ST": 180, "D1": 225, "H1": 270, "D3": 315}
FOF_FIRE_R = 5.0                   # 火：線の人からこれより離れていたら「頭割りから離れていた」（ヤルム）
FOF_BOLT_DY = 2.1                  # 雷：無色が立つ南北の距離（ヤルム）
FOF_BOLT_TOL = 2.5                 # 雷：その位置からこれより離れていたら「ずれ」（ヤルム）
FOF_SIDE_MARGIN = 1.0              # 中心線からこれ以内は東西を判定しない（ヤルム）
FOF_INTERVAL_MS = 2500             # 線の解決の間隔（途中で倒れて解決が抜けても何本目か分かるように）
FOF_NAME = "シンソイルセヴァー"

PURE_HEALERS = {"WhiteMage", "Astrologian"}
MELEE = {"Monk", "Dragoon", "Ninja", "Samurai", "Reaper", "Viper"}
PHYS_RANGED = {"Bard", "Machinist", "Dancer"}


def role8(sub, pid, mt):
    """開幕の散開が使えないときの推定ロール：MT はボスのオートアタックを一番受けた人、H1 はピュアヒーラー、
    近接は D1（D1/D2 は区別しない）、物理遠隔は D3、キャスターは D4"""
    if sub in TANKS:
        return "MT" if pid == mt else "ST"
    if sub in HEALERS:
        return "H1" if sub in PURE_HEALERS else "H2"
    return "D1" if sub in MELEE else "D3" if sub in PHYS_RANGED else "D4"


def opening_roles(run, players):
    """P1 開幕の散開の方角から担当ロールを決める。決められなければ None"""
    t = next((o["t"] for o in run.occ if (o["a"], o["k"]) == OPENING_KEY), None)
    if t is None:
        return None
    pts, pids = run.snapshot(t - 300)
    pts_pids = [(pt, p) for pt, p in zip(pts, pids) if p in players]
    if len(pts_pids) != len(OPENING_SLOTS):
        return None
    names = list(OPENING_SLOTS)
    ang = lambda x, y: math.degrees(math.atan2(x - CENTER[0], -(y - CENTER[1]))) % 360
    cost = [[abs((ang(*pt) - OPENING_SLOTS[n] + 180) % 360 - 180) for n in names] for pt, _ in pts_pids]
    return {p: names[j] for (_, p), j in zip(pts_pids, hungarian(cost))}


def fof_check(events, run):
    """シンソイルセヴァーの立ち位置を判定する。戻り値は check_run と同じ形のリスト（解決ごと）"""
    # レポートには別のプルの参加者もいるので、このプルで座標が記録されている人だけ
    P = {p: a for p, a in run.players.items() if run.tracks.get(p)}
    st = next((e["timestamp"] for e in events if e.get("type") == "begincast" and e.get("abilityGameID") in FOF_CAST_IDS), None)
    if st is None:
        return []
    marks = [e for e in events if e.get("type") == "applydebuff" and e.get("abilityGameID") == FOF_MARK_ID
             and e.get("targetID") in P and st - 1000 <= e["timestamp"] <= st + 15000][:4]
    # k 本目の線の解決＝ボスの k 回目のシンブレイズ／シンボルトの詠唱（火の頭割りは組の全員に当たるので、
    # 線の人への命中では順番を決めない）。立ち位置は、その技が最初に当たる0.3秒前で見る
    casts = [e for e in events if e.get("type") == "cast" and e.get("abilityGameID") in FOF_FIRE_IDS | FOF_BOLT_IDS
             and st < e["timestamp"] < st + 30000]
    tethers = []
    for c in casts:
        i = round((c["timestamp"] - casts[0]["timestamp"]) / FOF_INTERVAL_MS)  # 何本目（0始まり）
        if i >= len(marks) or any(t["n"] == i + 1 for t in tethers):
            continue
        hit = next((e for e in events if e.get("type") == "damage" and e.get("abilityGameID") == c["abilityGameID"]
                    and e["timestamp"] >= c["timestamp"]), None)
        if hit is None:
            continue
        tethers.append({"n": i + 1, "pid": marks[i]["targetID"], "fire": c["abilityGameID"] in FOF_FIRE_IDS,
                        "t": hit["timestamp"] - 300, "west": i % 2 == 0})
    if not tethers:
        return []
    roles = opening_roles(run, P)
    same_rank = {}
    if roles is None:   # 開幕の散開が使えないときは推定（MT/ST と D1/D2 は区別しない）
        autos = Counter(e["targetID"] for e in events if e.get("type") == "damage" and e.get("abilityGameID") in FOF_AUTO_IDS
                        and e.get("targetID") in P and e["timestamp"] < st)
        mt = autos.most_common(1)[0][0] if autos else None
        roles = {p: role8(P[p]["subType"], p, mt) for p in P}
        same_rank = FOF_SAME_RANK
    tpids = {m["targetID"] for m in marks}
    # 線の人の西東は線の順番、無色の西東は優先順位（上位2人が西）。境目が同じ組なら、その人たちはどちらでもよい
    side_of = {m["targetID"]: i % 2 == 0 for i, m in enumerate(marks)}
    either = []   # 優先順位の順
    if len(marks) == 4:
        unt = sorted((p for p in P if p not in tpids), key=lambda p: FOF_PRIORITY.index(roles[p]))
        for k, p in enumerate(unt):
            side_of[p] = k < 2
        rank = lambda p: same_rank.get(roles[p], roles[p])
        if len(unt) == 4 and rank(unt[1]) == rank(unt[2]):
            either = [p for p in unt if rank(p) == rank(unt[1])]
    fd = run.first_death()
    out, reported = [], set()
    for t in tethers:
        if t["t"] > fd:
            break
        pts, pids = run.snapshot(t["t"])
        if t["pid"] not in pids:
            continue
        pos = dict(zip(pids, pts))
        x0, y0 = pos[t["pid"]]
        color = "火" if t["fire"] else "雷"
        side = lambda w: "西" if w else "東"
        expected = {p: (x, y, RANGE_MIN) for p, (x, y) in pos.items()}
        flags = []
        wrong_side = set()   # 東西を間違えた人（組の中の立ち方は判定しない。二重に数えないため）

        def flag(p, key, msg, exp):
            expected[p] = (exp[0], exp[1], RANGE_MIN)
            if (p, key) not in reported:
                reported.add((p, key))
                flags.append({"pid": p, "kind": "fof", "msg": msg, "dev": math.dist(pos[p], exp)})

        # どちらでもよい2人（MT/ST など）が2人とも同じ側にいたら、どちらか一方は反対側のはず
        ei = [p for p in either if p in pos and abs(pos[p][0] - 100) > FOF_SIDE_MARGIN]
        if len(ei) == 2 and (pos[ei[0]][0] < 100) == (pos[ei[1]][0] < 100):
            here = pos[ei[0]][0] < 100
            names = "・".join(roles[p] for p in ei)
            for p in ei:
                wrong_side.add(p)
                flag(p, "side", f"無色の{names}のどちらか一方は{side(not here)}で処理するはずが、2人とも{side(here)}にいた",
                     (200 - pos[p][0], pos[p][1]))
        # 東西（線の人・無色）
        for p, (x, y) in pos.items():
            if p not in side_of or p in either or abs(x - 100) <= FOF_SIDE_MARGIN:
                continue
            if (x < 100) != side_of[p]:
                wrong_side.add(p)
                who = f"線{[i + 1 for i, m in enumerate(marks) if m['targetID'] == p][0]}の人" if p in tpids else \
                    f"無色（優先 {roles[p]}）"
                flag(p, "side", f"{who}は{side(side_of[p])}で処理するはずが{side(not side_of[p])}にいた", (200 - x, y))
        # 組の中の立ち方（線の人と同じ側にいるはずの人。どちらでもよい人は実際にいた側で数える）
        group = [p for p in pos if p != t["pid"] and p not in wrong_side
                 and (((pos[p][0] < 100) == t["west"]) if p in either else side_of.get(p) == t["west"])]
        if t["fire"]:
            for p in group:
                d = math.dist(pos[p], (x0, y0))
                if d > FOF_FIRE_R:
                    flag(p, f"fire{t['n']}", f"火の線（{t['n']}本目）の頭割りから{d:.1f}ヤルム離れていた", (x0, y0))
        else:
            spots = [(x0, y0 - FOF_BOLT_DY), (x0, y0 + FOF_BOLT_DY)]
            unt = [p for p in group if p not in tpids]
            if len(unt) == 2:
                a, b = unt
                cost1 = math.dist(pos[a], spots[0]) + math.dist(pos[b], spots[1])
                cost2 = math.dist(pos[a], spots[1]) + math.dist(pos[b], spots[0])
                pairs = [(a, spots[0]), (b, spots[1])] if cost1 <= cost2 else [(a, spots[1]), (b, spots[0])]
                for p, sp in pairs:
                    d = math.dist(pos[p], sp)
                    if d > FOF_BOLT_TOL:
                        flag(p, f"bolt{t['n']}", f"雷の線（{t['n']}本目）の{'北' if sp[1] < y0 else '南'}の位置から{d:.1f}ヤルムずれていた", sp)
        out.append({"cp": {"name": FOF_NAME, "occurrence": t["n"], "ability": None}, "t": t["t"],
                    "pids": pids, "pts": pts, "expected": [expected[p] for p in pids], "type": color,
                    "flags": flags, "group_flags": [], "anchors": {}, "mech_label": f"{FOF_NAME}（{t['n']}本目・{color}）"})
    return out


# ---------------------------------------------------------------- ギミック別：アポカリプス（P3）
# 6人にダークウォタガ（頭割り）がつく（同じ秒数の2人が3組）。8人は4人ずつ2つの組に分かれて頭割りを受ける。
# クリアログで確かめた野良主流（りりド）の組分け：水の同じ秒数の2人、無職の2人は、それぞれ優先順位（FOF_PRIORITY）
# が上の人が同じ組（優先側）に入る。ただし MT と ST、H1 と H2 が同じ秒数のときはどちらがどちらでもよい（29件すべて一致）
APOC_WATER_ID = 1002461            # ディレイスペル：ダークウォタガ
APOC_HIT_ID = 40271                # ダークウォタガ（頭割りの命中）
APOC_NEAR_MS = 5000                # デバフの予定の時刻からこの時間以内の命中を、その頭割りとみなす
APOC_EITHER = [{"MT", "ST"}, {"H1", "H2"}]
APOC_BATCH_MS = 1000               # 6人に同時につく（この時間以内）
APOC_NAME = "アポカリプス"


def _two_groups(pts):
    """座標を2つの組に分ける（一番離れた2人から始める 2-means）。戻り値: 各点の組（0/1）と組の中心"""
    n = len(pts)
    a, b, far = 0, 1, -1.0
    for i in range(n):
        for j in range(i + 1, n):
            d = math.dist(pts[i], pts[j])
            if d > far:
                a, b, far = i, j, d
    cen = [pts[a], pts[b]]
    lab = [0] * n
    for _ in range(10):
        lab = [0 if math.dist(p, cen[0]) <= math.dist(p, cen[1]) else 1 for p in pts]
        for g in (0, 1):
            m = [p for p, l in zip(pts, lab) if l == g]
            if m:
                cen[g] = (sum(x for x, _ in m) / len(m), sum(y for _, y in m) / len(m))
    return lab, cen


def apoc_check(events, run):
    """アポカリプスの頭割りの組分けを判定する。戻り値は check_run と同じ形のリスト（頭割りごと）"""
    P = {p: a for p, a in run.players.items() if run.tracks.get(p)}
    apps = [e for e in events if e.get("type") == "applydebuff" and e.get("abilityGameID") == APOC_WATER_ID
            and e.get("targetID") in P and e.get("duration")]
    batch = None
    for i, e in enumerate(apps):
        b = [x for x in apps[i:] if x["timestamp"] - e["timestamp"] <= APOC_BATCH_MS]
        durs = Counter(x["duration"] for x in b)
        if len(b) == 6 and len(durs) == 3 and all(v == 2 for v in durs.values()):
            batch = b
            break
    if batch is None:
        return []
    roles = opening_roles(run, P)
    if roles is None:
        return []
    t0 = batch[0]["timestamp"]
    waters = sorted({x["duration"] for x in batch})
    units = [(f"水（{round(d / 1000)}秒）", [x["targetID"] for x in batch if x["duration"] == d]) for d in waters]
    wset = {x["targetID"] for x in batch}
    non = [p for p in P if p not in wset and p in roles]
    if len(non) == 2:
        units.append(("無職", non))
    out = []
    hits = [o["t"] for o in run.occ if o["a"] == APOC_HIT_ID and o["t"] > t0]
    for k, d in enumerate(waters):
        # 立ち位置は、実際の命中の0.3秒前で見る（デバフの予定の時刻とは少しずれる）
        near = [h for h in hits if abs(h - (t0 + d)) <= APOC_NEAR_MS]
        if not near:
            continue
        t = min(near, key=lambda h: abs(h - (t0 + d))) - 300
        pts, pids = run.snapshot(t)
        if len(pts) < 6:
            continue
        lab, cen = _two_groups(pts)
        cl = dict(zip(pids, lab))
        # 優先側の組＝優先が上の人が多くいる組
        votes = [0, 0]
        for _, u in units:
            rs = {roles.get(p) for p in u}
            if len(u) != 2 or rs in APOC_EITHER or None in rs:
                continue
            hi, lo = sorted(u, key=lambda p: FOF_PRIORITY.index(roles[p]))
            if hi in cl:
                votes[cl[hi]] += 1
            if lo in cl:
                votes[1 - cl[lo]] += 1
        if votes[0] == votes[1]:
            continue
        hc = 0 if votes[0] > votes[1] else 1
        flags, exp = [], {p: cl[p] for p in pids}
        for label, u in units:
            if len(u) != 2:
                continue
            ra, rb = (roles.get(p) for p in u)
            if {ra, rb} in APOC_EITHER:
                if all(p in cl for p in u) and cl[u[0]] == cl[u[1]]:
                    for p in u:
                        flags.append({"pid": p, "kind": "apoc", "dev": 0.0,
                                      "msg": f"{label}の{ra}・{rb}が同じ組にいた（どちらか一方は反対の組のはず）"})
                continue
            hi, lo = sorted(u, key=lambda p: FOF_PRIORITY.index(roles[p]))
            for p, want in ((hi, hc), (lo, 1 - hc)):
                if p not in cl:
                    continue
                exp[p] = want
                if cl[p] != want:
                    partner = lo if p == hi else hi
                    side = "優先側" if want == hc else "非優先側"
                    msg = (f"{label}（優先 {roles[p]}）は{roles[partner]}と別の{side}の組のはずが、同じ組にいた"
                           if cl.get(partner) == cl[p] else f"{label}（優先 {roles[p]}）は{side}の組のはずが反対の組にいた")
                    flags.append({"pid": p, "kind": "apoc", "dev": math.dist(dict(zip(pids, pts))[p], cen[want]), "msg": msg})
        out.append({"cp": {"name": APOC_NAME, "occurrence": k + 1, "ability": None}, "t": t,
                    "pids": pids, "pts": pts, "expected": [(cen[exp[p]][0], cen[exp[p]][1], 2.0) for p in pids],
                    "type": "頭割り", "flags": flags, "group_flags": [], "anchors": {},
                    "mech_label": f"{APOC_NAME}（{k + 1}回目の頭割り）"})
    return out


# ---------------------------------------------------------------- ギミック別：塔の人数不足（P1 バーンストライク）
# 塔に人が足りないと「大爆発」（全体攻撃）になる。大爆発が起きた塔について、塔が解決した瞬間に
# ほかの塔にも爆印（タンク）にもかかわっていなかった人のうち、その塔に一番近い人を「塔に入るのが遅れた可能性」とする
TOWER_FAIL_IDS = {40136}                    # 大爆発
TOWER_SOAK_IDS = {40125, 40126, 40127, 40135}  # 爆発（塔の命中）
TOWER_TANK_IDS = {40169}                    # 爆印（タンクの担当）
TOWER_WINDOW_MS = 5000                      # 大爆発のこの時間前までの塔の解決を見る
TOWER_NAME = "バーンストライクの塔"
DIRS = ["北", "北東", "東", "南東", "南", "南西", "西", "北西"]


def dir_name(p):
    """フィールド中心から見た方角（8方位）"""
    ang = math.degrees(math.atan2(p[0] - CENTER[0], -(p[1] - CENTER[1]))) % 360
    return DIRS[int((ang + 22.5) // 45) % 8]


def tower_check(events, run):
    """塔に人が足りず大爆発が起きたとき、遅れた可能性のある人を出す。戻り値は check_run と同じ形のリスト"""
    out = []
    fails = [e for e in events if e.get("type") == "cast" and e.get("abilityGameID") in TOWER_FAIL_IDS
             and "x" in (e.get("sourceResources") or {})]
    for n, fe in enumerate(fails, 1):
        r = fe["sourceResources"]
        T = (r["x"] / 100, r["y"] / 100)
        tf = fe["timestamp"]
        # 塔の解決：大爆発の少し前に、同じ位置の塔が撃った「爆発」
        casts = [e for e in events if e.get("type") == "cast" and e.get("abilityGameID") in TOWER_SOAK_IDS
                 and tf - TOWER_WINDOW_MS <= e["timestamp"] <= tf]
        same = [e for e in casts if "x" in (e.get("sourceResources") or {})
                and math.dist((e["sourceResources"]["x"] / 100, e["sourceResources"]["y"] / 100), T) <= 1.0]
        if not same:
            continue
        tc = same[-1]["timestamp"]
        towers = [(e["sourceResources"]["x"] / 100, e["sourceResources"]["y"] / 100) for e in casts
                  if "x" in (e.get("sourceResources") or {})]
        dmg = [e for e in events if e.get("type") == "damage" and tc <= e["timestamp"] <= tc + 1500
               and e.get("targetID") in run.players]
        busy = {e["targetID"] for e in dmg if e.get("abilityGameID") in TOWER_SOAK_IDS | TOWER_TANK_IDS}
        here = [e["targetID"] for e in dmg if e.get("abilityGameID") == same[-1]["abilityGameID"]]
        t = min((e["timestamp"] for e in dmg if e.get("abilityGameID") == same[-1]["abilityGameID"]), default=tc + 600)
        pts, pids = run.snapshot(t)
        pos = dict(zip(pids, pts))
        cand = [p for p in pids if p not in busy]
        if not cand:
            continue
        late = min(cand, key=lambda p: math.dist(pos[p], T))
        d0 = math.dist(pos[late], T)
        lpts, lpids = run.snapshot(tf)
        d1 = math.dist(lpts[lpids.index(late)], T) if late in lpids else None
        where = dir_name(T)
        msg = (f"{where}の塔（{len(here)}人しか入っていなかった）に入るのが遅れた可能性："
               f"塔の解決の瞬間に塔の中心から{d0:.1f}ヤルム" + (f"（大爆発の時点で{d1:.1f}ヤルム）" if d1 is not None else ""))
        # 時刻は大爆発が当たった時刻（死亡が発生したギミックの判定に使う）。立ち位置は塔の解決の瞬間
        tb = min((e["timestamp"] for e in events if e.get("type") == "damage" and e.get("abilityGameID") in TOWER_FAIL_IDS
                  and e["timestamp"] >= tf), default=tf)
        out.append({"cp": {"name": TOWER_NAME, "occurrence": n, "ability": None}, "t": tb, "pids": pids, "pts": pts,
                    "expected": [(T[0], T[1], 3.0) if p == late else (pos[p][0], pos[p][1], 0.8) for p in pids],
                    "type": "塔", "flags": [{"pid": late, "kind": "tower", "dev": d0, "msg": msg}], "group_flags": [],
                    "anchors": {"tower": towers}, "mech_label": f"{TOWER_NAME}（{where}の塔で大爆発）"})
    return out


# ---------------------------------------------------------------- ギミック別：頭割りの人数不足（ダークウォタガ）
# 頭割り1つに入るのはクリアでは必ず4人。頭割りで誰かが倒れたとき、人数が足りなかった頭割りについて、入らなかった人がまとまっていて、
# 対象の人だけがそこから離れていたら「対象の人が組から離れていた」、そうでなければ対象から離れていた人を出す。
# この判定が出た瞬間は、テンプレートとの比較のずれは出さない（左右の取り違えで別の人が出やすいため）
STACK_HITS = {40271: 1002461}      # ダークウォタガ（命中）: ディレイスペル：ダークウォタガ（対象のデバフ）
STACK_SIZE = 4
STACK_FAR = 6.0                    # 対象と組の中心がこれより離れていたら「組から離れていた」（ヤルム）
STACK_GROUP = 6.0                  # 入らなかった人がこの距離以内にまとまっていれば「組」とみなす（ヤルム）
STACK_NAME = "ダークウォタガ（頭割り）"


def stack_check(events, run):
    out = []
    for o in run.occ:
        if o["a"] not in STACK_HITS:
            continue
        t, debuff = o["t"], STACK_HITS[o["a"]]
        dmg = [e for e in events if e.get("type") == "damage" and e.get("abilityGameID") == o["a"]
               and t <= e["timestamp"] <= t + 1500 and e.get("targetID") in run.players]
        if not any(e.get("overkill") for e in dmg):   # 頭割りで誰かが倒れたときだけ見る
            continue
        hit = {e["targetID"] for e in dmg}
        holders = sorted({e["targetID"] for e in events if e.get("type") == "removedebuff" and e.get("abilityGameID") == debuff
                          and abs(e["timestamp"] - t) <= 1500 and e.get("targetID") in run.players})
        pts, pids = run.snapshot_near(t)   # 頭割りの瞬間に一番近い座標の記録
        pos = dict(zip(pids, pts))
        holders = [h for h in holders if h in pos]
        if not holders:
            continue
        near = {p: min(holders, key=lambda h: math.dist(pos[p], pos[h])) for p in hit if p in pos}
        flags, exp = [], {p: (pos[p][0], pos[p][1], 0.8) for p in pids}
        for h in holders:
            n = sum(1 for p in near.values() if p == h)
            if n >= STACK_SIZE:
                continue
            others = [p for p in pids if p not in hit]
            if not others:
                continue
            cen = (sum(pos[p][0] for p in others) / len(others), sum(pos[p][1] for p in others) / len(others))
            spread = max(math.dist(pos[p], cen) for p in others)
            dh = math.dist(pos[h], cen)
            if dh > STACK_FAR and spread <= STACK_GROUP:
                exp[h] = (cen[0], cen[1], 3.0)
                flags.append({"pid": h, "kind": "stack", "dev": dh,
                              "msg": f"頭割りの対象なのに、組（{len(others)}人）から{dh:.1f}ヤルム離れていた（頭割りに入ったのは{n}人）"})
            else:
                for p in others:
                    d = math.dist(pos[p], pos[h])
                    if d > STACK_FAR:
                        exp[p] = (pos[h][0], pos[h][1], 3.0)
                        flags.append({"pid": p, "kind": "stack", "dev": d,
                                      "msg": f"頭割りに入っていなかった（対象から{d:.1f}ヤルム。頭割りに入ったのは{n}人）"})
        if flags:
            out.append({"cp": {"name": STACK_NAME, "occurrence": o["k"], "ability": None}, "t": t, "pids": pids, "pts": pts,
                        "expected": [exp[p] for p in pids], "type": "頭割り", "flags": flags, "group_flags": [],
                        "anchors": {}, "mech_label": f"{STACK_NAME}（{o['k']}回目・人数不足）"})
    return out


def drop_overlaps(checks, special):
    """専用の判定（頭割り）が出た瞬間の、テンプレートとの比較を除く"""
    ts = [r["t"] for r in special]
    return [r for r in checks if not any(abs(r["t"] - s) <= SAME_MOMENT_MS for s in ts)]


# ---------------------------------------------------------------- デバフの一覧（P3・P4）
# ギミックの開始から一定時間内に付いたギミックのデバフ（SIG_DEBUFFS）を、人ごとにまとめる
# 開始：[名前, 開始の技（詠唱の完了）または "apoc"（水が6人に同時に付いた時刻）, 前の余裕, 後ろの長さ]
MECH_LIST = [("時間圧縮", {40266}, 1000, 3000), ("アポカリプス", "apoc", 1000, 3000),
             ("光と闇の竜詩", {40239, 40301}, 1000, 15000), ("時間結晶", {40240, 40298}, 1000, 3000)]
MECH_HIDE = {1002458, 1002459}     # 名前の無いデバフ（Unknown_99A・99B）は出さない
SIGN_WINDOW_MS = 15000             # 開始からこの時間以内にプレイヤーに付いた目印（攻撃1 など）を出す
SIGN_BEFORE_MS = 10000             # 開始の前のこの時間に同じ目印が記録されていたら、前のギミックの残りとして出さない
                                   # （目印は一部の種類のイベントにしか記録されないので、一度でもあれば残りとみなす）
# 目印の番号（イベントの sourceMarker / targetMarker）。ゲームの目印の並び順と思われる
SIGN_NAMES = {1: "攻撃1", 2: "攻撃2", 3: "攻撃3", 4: "攻撃4", 5: "攻撃5", 6: "拘束1", 7: "拘束2", 8: "拘束3",
              9: "禁止1", 10: "禁止2", 11: "四角", 12: "丸", 13: "バツ", 14: "三角", 15: "攻撃6", 16: "攻撃7", 17: "攻撃8"}


def mech_debuffs(events, run):
    """[{"name", "t", "rows": {pid: [(時刻, デバフの gameID, 秒 or None)]}, "signs": {pid: 目印の番号}}]"""
    out = []
    for name, start, pre, post in MECH_LIST:
        if start == "apoc":
            apps = [e for e in events if e.get("type") == "applydebuff" and e.get("abilityGameID") == APOC_WATER_ID
                    and e.get("targetID") in run.players and e.get("duration")]
            t0 = None
            for i, e in enumerate(apps):
                if sum(1 for x in apps[i:] if x["timestamp"] - e["timestamp"] <= APOC_BATCH_MS) == 6:
                    t0 = e["timestamp"]
                    break
        else:
            t0 = next((e["timestamp"] for e in events if e.get("type") == "cast"
                       and e.get("abilityGameID") in start), None)   # 詠唱の完了（デバフはその直後に付く）
        if t0 is None:
            continue
        rows = defaultdict(list)
        signs, before = {}, defaultdict(set)
        for e in events:
            if t0 - SIGN_BEFORE_MS <= e["timestamp"] < t0:   # 開始の前から付いていた目印（前のギミックの残り）
                for side in ("source", "target"):
                    m, pid = e.get(side + "Marker"), e.get(side + "ID")
                    if m and pid in run.players:
                        before[pid].add(m)
            if t0 <= e["timestamp"] <= t0 + SIGN_WINDOW_MS:
                for side in ("source", "target"):
                    m, pid = e.get(side + "Marker"), e.get(side + "ID")
                    if m and pid in run.players and pid not in signs:
                        signs[pid] = m
            if not (t0 - pre <= e["timestamp"] <= t0 + post):
                continue
            if e.get("type") == "applydebuff" and e.get("abilityGameID") in SIG_DEBUFFS - MECH_HIDE \
                    and e.get("targetID") in run.players:
                dur = e.get("duration")
                rows[e["targetID"]].append((e["timestamp"], e["abilityGameID"], round(dur / 1000) if dur else None))
        if rows:
            # 付いた順（同じ秒に付いたものは、秒数の短い順）
            key = lambda x: (x[0] // 1000, x[2] or 0, str(x[1]))
            signs = {p: m for p, m in signs.items() if m not in before[p]}
            out.append({"name": name, "t": t0, "rows": {p: sorted(v, key=key) for p, v in rows.items()}, "signs": signs})
    return out
