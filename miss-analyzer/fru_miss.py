#!/usr/bin/env python3
"""
FF Logs ミス解析ツール（絶エデン / FRU 向け、他の零式・絶でも動作）

使い方:
    python fru_miss.py <FF LogsのURL>
    python fru_miss.py                 # 起動後にURLを貼り付け

URLに ?fight=12 や #fight=last が付いていればそのプルだけ、
付いていなければレポート内の全プルをまとめて解析します。

初回だけ FF Logs の API クライアントID / シークレットを聞かれます
（https://ja.fflogs.com/api/clients で作成）。fflogs_config.json に保存されます。
"""

import base64
import getpass
import html
import math
import json
import os
import re
import sys
import urllib.error
import urllib.request
import webbrowser
from collections import Counter, defaultdict
from pathlib import Path

import stratpos

TOKEN_URL = "https://www.fflogs.com/oauth/token"
API_URL = "https://ja.fflogs.com/api/v2/client"
SITE = "https://ja.fflogs.com"
HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE / "fflogs_config.json"
# 野良主流の立ち位置テンプレート（strat_learn.py で作る）。無ければ立ち位置チェックはしない
STRAT_PATH = HERE / "strat_templates.json"
DPS_PATH = HERE / "dps_medians.json"   # 野良クリアのジョブ別・フェーズ別 rDPS の中央値（dps_learn.py で作る）
DPS_WARN, DPS_BAD = 0.9, 0.8           # 中央値のこの割合未満を黄色・赤で出す
STRAT_MAP_MAX = 12  # 立ち位置ずれのある瞬間を1プルに何か所まで出すか
MOMENT_MS = 3000    # 死亡の瞬間と、この時間以内の立ち位置の比較は同じ瞬間としてまとめる
# 立ち位置図の背景に敷く床の画像（真上から見たもの）。matora さんの ff14sst の画像を直接読み込む
# （このリポジトリには入れない）。画像は 1440px 四方で、円の縁（713px）がフィールドの半径20ヤルム
FLOOR_ENCOUNTER = 1079   # 絶もうひとつの未来
FLOOR_BASE = "https://matora.xyz/ff14sst/sst_contents/image/floor/ex_eden/"
FLOOR_BY_PHASE = {1: "E11s-Arena.png", 2: "E08s-Arena.png", 3: "E12s-P2-Arena.png",
                  4: "E12s-P2-Arena.png", 5: "E12s-P1-Arena.png"}
FLOOR_HALF = 20 * 720 / 713   # 画像の中心から端までの長さ（ヤルム）
STRAT_CIRCLE_R = 1.0  # 立ち位置図の点線の〇（野良主流の担当位置）の半径（ヤルム。全員同じ大きさ）

# ミスの目印になるデバフ（日本語 / 英語どちらのログでも拾えるように両方）
# 処理上わざと付くもの（タンクスイッチ等）が混ざる場合は fflogs_config.json の
# "ignore_debuffs" に名前を追加すると除外できます。
MISTAKE_DEBUFFS = {
    "被ダメージ上昇": "被ダメ上昇",
    "Vulnerability Up": "被ダメ上昇",
    "ダメージ低下": "与ダメ低下",
    "Damage Down": "与ダメ低下",
}

# 全滅確定後の巻き込まれ死を区別するための閾値
WIPE_TAIL_MS = 5000  # 全滅プルの終了5秒以内の死亡は「全滅時」扱い
# 同じ攻撃でこの時間内に2人以上死んだら「巻き込み」（誘導ミス等、原因が別の人の可能性）
MASS_DEATH_MS = 2000
MASS_DEATH_MIN = 2
# 立ち位置図：致命打の何ミリ秒前からの移動を軌跡として描くか
POS_TRAIL_MS = 3000
POS_AFTER_MS = 300    # 立ち位置図は、その瞬間の直後のこの時間までの記録も見て、一番近い記録を使う
# 立ち位置図に描く敵：ボス（プレイヤーの攻撃を一番受けている敵）と、名前がこれに当たるもの
MAP_NPC_NAMES = {"氷面鏡", "Frozen Mirror", "楽しみの砂時計", "Sorrow's Hourglass"}
# gameID がこれ以上の NPC はギミック用の見えない補助オブジェクト
HELPER_GAME_ID = 2000000
# 誘導者の推定：鏡の扇は「鏡→対象者」を結んだ方向に出る。巻き込み死の死者が全員、
# 鏡から見て対象者と同じ方向（この角度以内）にいて、対象者が鏡の近く（この距離以内）
# にいれば、その人を「誘導者の可能性」とする
BAIT_ANGLE_TOL = 15   # 度
BAIT_MAX_DIST = 8     # ヤルム
# 誘導ビーム：発生源から「一番近い人」に向けて直線のビームが出て、延長線上の人にも当たる。
# 一番近い人（誘導者）の立ち位置が悪いと、後ろにいた人が巻き込まれる。
# 死者がビームに当たり、発生源→（一番近い生存者）の延長線上（中心線からこの距離以内）に
# いれば、その一番近い人を「誘導者の可能性」とし、死者は巻き込み扱いにする。
# 対象の技は言語に依存しないよう gameID で指定する。
BEAM_ABILITY_IDS = {
    40235, 40292,  # 絶エデン P3 時間圧縮・絶「シンメルトン」（発生源：楽しみの砂時計）
}
BEAM_HALF_WIDTH = 3   # ヤルム

JOBS = {
    "Paladin": "ナイト", "Warrior": "戦士", "DarkKnight": "暗黒", "Gunbreaker": "ガンブレ",
    "WhiteMage": "白", "Scholar": "学者", "Astrologian": "占星", "Sage": "賢者",
    "Monk": "モンク", "Dragoon": "竜", "Ninja": "忍者", "Samurai": "侍", "Reaper": "リーパー",
    "Viper": "ヴァイパー", "Bard": "詩人", "Machinist": "機工", "Dancer": "踊り子",
    "BlackMage": "黒", "Summoner": "召喚", "RedMage": "赤", "Pictomancer": "ピクト",
    "BlueMage": "青",
}
# ---------------------------------------------------------------- 設定・認証
def load_config():
    cfg = {}
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cid = os.environ.get("FFLOGS_CLIENT_ID") or cfg.get("client_id")
    sec = os.environ.get("FFLOGS_CLIENT_SECRET") or cfg.get("client_secret")
    if not cid or not sec:
        print("FF Logs の API クライアントが必要です（初回のみ）。")
        print("  1. https://ja.fflogs.com/api/clients を開いて「Create Client」")
        print("  2. 名前は自由、Redirect URL は http://localhost でOK、Public Client はチェックしない")
        print("  3. 表示された Client ID と Client Secret を下に貼り付け\n")
        cid = input("Client ID: ").strip()
        sec = getpass.getpass("Client Secret（入力は表示されません）: ").strip()
        cfg["client_id"], cfg["client_secret"] = cid, sec
        cfg.setdefault("ignore_debuffs", [])
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"→ {CONFIG_PATH.name} に保存しました\n")
    cfg["client_id"], cfg["client_secret"] = cid, sec
    return cfg


def get_token(cid, sec):
    auth = base64.b64encode(f"{cid}:{sec}".encode()).decode()
    req = urllib.request.Request(
        TOKEN_URL, data=b"grant_type=client_credentials",
        headers={"Authorization": f"Basic {auth}",
                 "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["access_token"]
    except urllib.error.HTTPError as e:
        sys.exit(f"トークン取得に失敗しました（{e.code}）。Client ID / Secret を確認してください。"
                 f"\n設定し直すときは {CONFIG_PATH.name} を削除して再実行。")


class Api:
    def __init__(self, token):
        self.token = token

    def gql(self, query, variables):
        body = json.dumps({"query": query, "variables": variables}).encode()
        req = urllib.request.Request(API_URL, data=body, headers={
            "Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                res = json.load(r)
        except urllib.error.HTTPError as e:
            sys.exit(f"FF Logs API エラー {e.code}: {e.read()[:300].decode(errors='ignore')}")
        if res.get("errors"):
            msg = res["errors"][0].get("message", res["errors"])
            sys.exit(f"FF Logs API エラー: {msg}\n（非公開ログは解析できません。公開設定を確認してください）")
        return res["data"]


# ---------------------------------------------------------------- 取得
REPORT_Q = """
query($code:String!){ reportData{ report(code:$code){
  title startTime
  fights(killType:Encounters){ id encounterID name startTime endTime kill
    fightPercentage lastPhase phaseTransitions{ id startTime } }
  phases{ encounterID phases{ id name } }
  masterData(translate:true){
    actors(type:"Player"){ id name subType server }
    npcs: actors(type:"NPC"){ id name gameID }
    abilities{ gameID name } }
}}}"""

EVENTS_Q = """
query($code:String!,$f:[Int]!,$dt:EventDataType!,$h:HostilityType!,$s:Float!,$e:Float!){
 reportData{ report(code:$code){
  events(fightIDs:$f,dataType:$dt,hostilityType:$h,startTime:$s,endTime:$e,limit:10000,translate:true){
    data nextPageTimestamp }}}}"""


POS_Q = """
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){
 reportData{ report(code:$code){
  events(fightIDs:$f,hostilityType:Friendlies,startTime:$s,endTime:$e,limit:10000,includeResources:true){
    data }}}}"""


def fetch_positions(api, code, fight, t_end, players):
    """t_end までの POS_TRAIL_MS 間の座標を、イベントの source/targetResources から集める。
    戻り値: ({キー: [(ts, x, y), ...]}（x, y はヤルム）, プレイヤーが攻撃した相手の回数)
    キーはプレイヤーなら actorID、敵なら (actorID, instance)。
    鏡などは同じ actorID に複数の個体（instance）がいるので分けて扱う。"""
    d = api.gql(POS_Q, {"code": code, "f": [fight["id"]],
                        "s": t_end - POS_TRAIL_MS, "e": t_end + POS_AFTER_MS + 1})
    def key(e, side):
        aid = e.get(side + "ID")
        return aid if aid in players else (aid, e.get(side + "Instance") or 1)

    pos = defaultdict(list)
    attacked = Counter()
    for e in d["reportData"]["report"]["events"]["data"]:
        if e.get("type") == "damage" and e.get("sourceID") in players and e.get("targetID") not in players:
            attacked[key(e, "target")] += 1
        for side in ("source", "target"):
            r, aid = e.get(side + "Resources"), e.get(side + "ID")
            if r and "x" in r and aid is not None and aid >= 0:
                pos[key(e, side)].append((e["timestamp"], r["x"] / 100, r["y"] / 100))
    # 座標はイベントがあったときしか記録されないので、直前の記録が古ければ直後の記録を最後に足す
    # （図はリストの最後の座標を使う）
    for k, v in list(pos.items()):
        v.sort()
        pre = [s for s in v if s[0] <= t_end]
        post = [s for s in v if s[0] > t_end]
        if post and (not pre or t_end - pre[-1][0] > post[0][0] - t_end):
            pre.append(post[0])
        if pre:
            pos[k] = pre
        else:
            del pos[k]
    return pos, attacked


ALL_EVENTS_Q = """
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){ reportData{ report(code:$code){
  events(fightIDs:$f,startTime:$s,endTime:$e,limit:10000,includeResources:true){ data nextPageTimestamp }}}}"""


def fetch_all_events(api, code, fight):
    """立ち位置チェック用：プル全体のイベントを座標つきで取得"""
    out, start = [], fight["startTime"]
    while start is not None:
        d = api.gql(ALL_EVENTS_Q, {"code": code, "f": [fight["id"]], "s": start, "e": fight["endTime"]})
        ev = d["reportData"]["report"]["events"]
        out.extend(ev["data"])
        start = ev.get("nextPageTimestamp")
    return out


def load_dps():
    if not DPS_PATH.exists():
        return None
    return json.loads(DPS_PATH.read_text(encoding="utf-8"))


DPS_TABLE_Q = """
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){ reportData{ report(code:$code){
  table(fightIDs:$f,dataType:DamageDone,startTime:$s,endTime:$e) }}}"""


def phase_windows(fight):
    """[(フェーズid, 開始, 終了)]。終了は次のフェーズの開始（最後はプルの終わり）"""
    tr = sorted(fight.get("phaseTransitions") or [], key=lambda x: x["startTime"])
    if not tr:
        return [(1, fight["startTime"], fight["endTime"])]
    out = []
    for i, x in enumerate(tr):
        end = tr[i + 1]["startTime"] if i + 1 < len(tr) else fight["endTime"]
        if end > x["startTime"]:
            out.append((x["id"], x["startTime"], end))
    return out


def rdps_table(api, code, fid, s, e):
    """その期間の rDPS [(名前, ジョブ, rDPS)]（リミットブレイクは除く）。
    FF Logs と同じく、ボスに攻撃できない時間（damageDowntime）を除いた時間で割る"""
    d = api.gql(DPS_TABLE_Q, {"code": code, "f": [fid], "s": s, "e": e})["reportData"]["report"]["table"]["data"]
    sec = max(1.0, ((d.get("totalTime") or (e - s)) - (d.get("damageDowntime") or 0)) / 1000)
    return [(x["name"], x["type"], x.get("totalRDPS", x.get("total", 0)) / sec)
            for x in d.get("entries", []) if x.get("type") not in ("LimitBreak", "Pet")]


def median_at(m, sec):
    """フェーズの開始から sec 秒までの rDPS の中央値（30秒ごとの値を直線でつなぐ）。無ければフェーズ全体の中央値"""
    pts = [(k, v) for k, v, n in m.get("curve", []) if n >= 3]
    if not pts:
        return m["median"]
    if sec <= pts[0][0]:
        return pts[0][1]
    for (k0, v0), (k1, v1) in zip(pts, pts[1:]):
        if sec <= k1:
            return v0 + (v1 - v0) * (sec - k0) / (k1 - k0)
    return pts[-1][1]


def check_dps(api, code, fight, dps, deaths, phase_name):
    """ワイプしたプルの、フェーズごとの rDPS を野良クリアの中央値と比べる"""
    out = []
    wins = phase_windows(fight)
    if wins:
        # 最後のフェーズは、そのフェーズで最初に誰かが倒れた時点まで（全滅後の時間で薄まらないように）
        ph, s, e = wins[-1]
        first = min((d["ts"] for d in deaths if s <= d["ts"] < e), default=e)
        if first - s >= 5000:
            wins[-1] = (ph, s, first)
    for k, (ph, s, e) in enumerate(wins):
        med = (dps["phases"].get(str(ph)) or {}).get("jobs", {})
        rows = []
        partial = k == len(wins) - 1
        for name, job, v in rdps_table(api, code, fight["id"], s, e):
            m = med.get(job)
            died = any(d["name"] == name and s <= d["ts"] <= e for d in deaths)
            # 全滅したフェーズは、野良クリアの「フェーズの開始から同じ秒数まで」の中央値と比べる
            ref = (median_at(m, (e - s) / 1000) if partial else m["median"]) if m else None
            rows.append({"name": name, "job": job, "rdps": v, "median": ref,
                         "n": m["n"] if m else 0, "ratio": v / ref if ref else None, "died": died})
        out.append({"phase": phase_name(ph), "partial": partial, "sec": (e - s) / 1000, "rows": rows})
    return out


def load_strat():
    if not STRAT_PATH.exists():
        return None
    return json.loads(STRAT_PATH.read_text(encoding="utf-8"))


def floor_url(fight, t):
    """時刻 t のフェーズの床の画像の URL（対応していないボスなら None）"""
    if fight.get("encounterID") != FLOOR_ENCOUNTER:
        return None
    ph = 1
    for x in fight.get("phaseTransitions") or []:
        if x["startTime"] <= t:
            ph = x["id"]
    return FLOOR_BASE + FLOOR_BY_PHASE[ph] if ph in FLOOR_BY_PHASE else None


# フィールドマーカー（FF Logs にはマーカーの記録が無いので、いつもの配置を描く）：
# A 北・B 東・C 南・D 西、1 北東・2 南東・3 南西・4 北西。色はゲームと同じ（A/1 赤・B/2 黄・C/3 青・D/4 紫）
WAYMARK_R = 9.5    # フィールド中心からの距離（ヤルム）。P3 の砂時計と同じ円
WAYMARKS = [("A", 0, "#e04848"), ("B", 90, "#e0c040"), ("C", 180, "#4890e0"), ("D", 270, "#a060e0"),
            ("1", 45, "#e04848"), ("2", 135, "#e0c040"), ("3", 225, "#4890e0"), ("4", 315, "#a060e0")]


def waymark_svg(X, Y, k):
    h = []
    for name, deg, col in WAYMARKS:
        x = 100 + WAYMARK_R * math.sin(math.radians(deg))
        y = 100 - WAYMARK_R * math.cos(math.radians(deg))
        r = 1.1 * k
        shape = (f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='{r:.1f}'" if name.isalpha() else
                 f"<rect x='{X(x) - r:.1f}' y='{Y(y) - r:.1f}' width='{2 * r:.1f}' height='{2 * r:.1f}'")
        h.append(f"{shape} fill='{col}' fill-opacity='.25' stroke='{col}' stroke-width='1.5'/>"
                 f"<text x='{X(x):.1f}' y='{Y(y) + 4.5:.1f}' text-anchor='middle' font-size='13' font-weight='700' "
                 f"fill='#fff'>{name}</text>")
    return "".join(h)


def floor_svg(url, X, Y, k):
    """立ち位置図の背景の床（フィールド中心 x=100, y=100 に合わせて敷く）"""
    if not url:
        return ""
    return (f"<image href='{esc(url)}' x='{X(100 - FLOOR_HALF):.1f}' y='{Y(100 - FLOOR_HALF):.1f}' "
            f"width='{2 * FLOOR_HALF * k:.1f}' height='{2 * FLOOR_HALF * k:.1f}' opacity='.8' preserveAspectRatio='none'/>")


def check_strat(api, code, fight, tm, players, npcs, abil, phase_at, snaps=()):
    """野良主流のクリアログから作ったテンプレートと、このプルの立ち位置を比べる。
    snaps（死亡の瞬間の立ち位置図）には、近くに学習済みのギミックがあれば担当位置（"expected"）を付ける"""
    real_players = {k: v for k, v in players.items() if v["subType"] not in ("LimitBreak", "Unknown")}
    events = fetch_all_events(api, code, fight)
    run = stratpos.Run(events, real_players, npcs, fight["startTime"])
    # テンプレートとの比較に、ギミック別の判定（シンソイルセヴァー）を加えて時刻順に並べる。
    # 立ち位置ずれは、死亡が発生したギミックだけを見る
    stack = [r for r in stratpos.stack_check(events, run) if run.death_near(r["t"])]
    checks = sorted(stratpos.drop_overlaps(stratpos.check_run(tm, run, only_deaths=True), stack) + stack
                    + [r for r in stratpos.fof_check(events, run) + stratpos.apoc_check(events, run)
                       + stratpos.tower_check(events, run)
                       if run.death_near(r["t"])], key=lambda r: r["t"])
    for sn in snaps:
        sn["expected"] = stratpos.expected_at(tm, run, sn["t"])
    rows = []
    for r in checks:
        mech = r.get("mech_label") or f"{abil.get(r['cp']['ability'], r['cp']['name'])}#{r['cp']['occurrence']}"
        r["mech"], r["time"] = mech, mmss(r["t"] - fight["startTime"])
        for fl in r["flags"]:
            rows.append({"pid": fl["pid"], "name": players[fl["pid"]]["name"], "time": r["time"], "t": r["t"],
                         "phase": phase_at(fight, r["t"]), "mech": mech, "kind": fl["kind"],
                         "dev": fl["dev"], "lim": fl.get("lim"), "slot_role": fl.get("slot_role"),
                         "msg": (fl.get("msg") or "") + (f"（{players[fl['swap']]['name']}と場所が入れ替わっていた）"
                                                         if fl.get("swap") in players else "") or None,
                         "type": r["type"]})
    groups = [{"time": r["time"], "t": r["t"], "phase": phase_at(fight, r["t"]), "mech": r["mech"], "n": len(r["group_flags"]),
               "role": sum(f["kind"] == "role" for f in r["group_flags"]),
               "debuff": sum(f["kind"] == "debuff" for f in r["group_flags"])} for r in checks if r["group_flags"]]
    return {"checked": len(checks), "rows": rows, "groups": groups,
            "snaps": [r for r in checks if r["flags"]][:STRAT_MAP_MAX],
            "mechs": mech_table(events, run, abil, fight)}


ROLE8_ORDER = ["MT", "ST", "H1", "H2", "D1", "D2", "D3", "D4"]


def mech_label(abil, key, sec):
    """デバフの表示名（「ディレイスペル：」は省き、秒数を付ける）"""
    name = abil.get(key, str(key)).replace("ディレイスペル：", "")
    return f"{name}（{sec}秒）" if sec else name


def mech_table(events, run, abil, fight):
    """時間圧縮・アポカリプス・竜詩・時間結晶で、誰にどのデバフが付いたか"""
    roles = stratpos.opening_roles(run, {p: a for p, a in run.players.items() if run.tracks.get(p)}) or {}
    out = []
    for m in stratpos.mech_debuffs(events, run):
        alive = [p for p in run.players if run.tracks.get(p) and run.deaths.get(p, math.inf) > m["t"]]
        rows = [{"pid": p, "role": roles.get(p, ""),
                 "items": list(dict.fromkeys(mech_label(abil, k, s) for _, k, s in m["rows"].get(p, []))) or ["なし"],
                 "sign": stratpos.SIGN_NAMES.get(m["signs"].get(p), str(m["signs"].get(p))) if m["signs"].get(p) else ""}
                for p in dict.fromkeys(list(m["rows"]) + alive)]
        rows.sort(key=lambda r: (ROLE8_ORDER.index(r["role"]) if r["role"] in ROLE8_ORDER else 99, r["pid"]))
        out.append({"name": m["name"], "time": mmss(m["t"] - fight["startTime"]), "rows": rows})
    return out


def render_mechs(mechs, players):
    h = ["<h3 class='st'>デバフ・目印</h3><div class='sub'>各ギミックの開始時に付いたデバフ（秒数）と、開始から15秒以内に付いた目印（攻撃1 など）。"
         "ロールは P1 開幕の散開から決めたもの。</div>"]
    for m in mechs:
        h.append(f"<h4>{esc(m['name'])}（{m['time']}）</h4><table><tr><th>ロール</th><th>プレイヤー</th><th>目印</th><th>デバフ</th></tr>")
        for r in m["rows"]:
            a = players[r["pid"]]
            h.append(f"<tr><td>{esc(r['role'])}</td><td>{esc(a['name'])}（{esc(JOBS.get(a['subType'], a['subType']))}）</td>"
                     f"<td>{esc(r['sign'])}</td>"
                     f"<td>{esc('、'.join(r['items']))}</td></tr>")
        h.append("</table>")
    return "".join(h)


def fetch_events(api, code, fight, data_type):
    out, start = [], fight["startTime"]
    while start is not None:
        d = api.gql(EVENTS_Q, {"code": code, "f": [fight["id"]], "dt": data_type,
                               "h": "Friendlies", "s": start, "e": fight["endTime"]})
        ev = d["reportData"]["report"]["events"]
        out.extend(ev["data"])
        start = ev.get("nextPageTimestamp")
    return out


def parse_url(text):
    text = text.strip()
    m = re.search(r"reports/([A-Za-z0-9]{16})", text) or re.fullmatch(r"([A-Za-z0-9]{16})", text)
    if not m:
        sys.exit("FF Logs のレポートURLが読み取れませんでした: " + text)
    f = re.search(r"fight=(\d+|last)", text)
    return m.group(1), (f.group(1) if f else None)


# ---------------------------------------------------------------- 解析
def mmss(ms):
    s = max(0, int(ms // 1000))
    return f"{s // 60}:{s % 60:02d}"


def analyze(api, code, fight_sel, cfg):
    print("レポート情報を取得中…")
    rep = api.gql(REPORT_Q, {"code": code})["reportData"]["report"]
    if rep is None:
        sys.exit("レポートが見つかりません（URL違い or 非公開）")
    fights = rep["fights"]
    if not fights:
        sys.exit("このレポートにボス戦が見つかりません")
    if fight_sel == "last":
        fights = [fights[-1]]
    elif fight_sel:
        fights = [f for f in fights if f["id"] == int(fight_sel)]
        if not fights:
            sys.exit(f"fight={fight_sel} が見つかりません")

    players = {a["id"]: a for a in rep["masterData"]["actors"]}
    npcs = {a["id"]: a for a in rep["masterData"].get("npcs") or []}
    abil = {a["gameID"]: a["name"] for a in rep["masterData"]["abilities"]}
    phase_names = {}
    for p in rep.get("phases") or []:
        phase_names[p["encounterID"]] = {ph["id"]: ph["name"] for ph in p["phases"]}
    ignore = set(cfg.get("ignore_debuffs", []))
    strat_tm = load_strat()
    dps_med = load_dps()

    def pname(pid):
        a = players.get(pid)
        return a["name"] if a else f"#{pid}"

    def phase_at(fight, ts):
        cur = None
        for t in fight.get("phaseTransitions") or []:
            if t["startTime"] <= ts:
                cur = t["id"]
        if cur is None:
            return ""
        return phase_names.get(fight["encounterID"], {}).get(cur, f"P{cur}")

    pulls = []
    for i, f in enumerate(fights, 1):
        print(f"  [{i}/{len(fights)}] プル #{f['id']} を解析中…")
        deaths = [e for e in fetch_events(api, code, f, "Deaths")
                  if e.get("type") == "death" and e.get("targetID") in players]
        dmg = [e for e in fetch_events(api, code, f, "DamageTaken")
               if e.get("type") == "damage" and e.get("targetID") in players]
        debuffs = [e for e in fetch_events(api, code, f, "Debuffs")
                   if e.get("type") in ("applydebuff", "applydebuffstack")
                   and e.get("targetID") in players]

        hits_by_target = defaultdict(list)
        for e in dmg:
            hits_by_target[e["targetID"]].append(e)

        death_rows = []
        for n, d in enumerate(sorted(deaths, key=lambda e: e["timestamp"]), 1):
            ts = d["timestamp"]
            prior = [h for h in hits_by_target[d["targetID"]] if ts - 10000 <= h["timestamp"] <= ts]
            last_hits = prior[-3:]
            kid = d.get("killingAbilityGameID") or d.get("abilityGameID")
            if not kid and last_hits:
                kid = last_hits[-1].get("abilityGameID")
            killer = abil.get(kid, "不明") if kid else "不明（デバフ/即死など）"
            kill_hits = [h for h in prior if h.get("abilityGameID") == kid]
            kill_ts = kill_hits[-1]["timestamp"] if kill_hits else ts
            kh = kill_hits[-1] if kill_hits else {}
            kill_src = (kh.get("sourceID"), kh.get("sourceInstance") or 1) if kh.get("sourceID") is not None else None
            death_rows.append({
                "n": n, "pid": d["targetID"], "name": pname(d["targetID"]), "ts": ts,
                "kill_ts": kill_ts, "kill_id": kid, "kill_src": kill_src,
                "time": mmss(ts - f["startTime"]), "phase": phase_at(f, ts),
                "ability": killer,
                "wipe_tail": (not f["kill"]) and f["endTime"] - ts <= WIPE_TAIL_MS,
                "hits": [{"ability": abil.get(h.get("abilityGameID"), "?"),
                          "amount": h.get("amount", 0) + h.get("absorbed", 0),
                          "overkill": h.get("overkill", 0),
                          "time": mmss(h["timestamp"] - f["startTime"])} for h in last_hits],
                "mass": 0, "baited_by": None,
            })
        mark_mass_deaths(death_rows)
        snaps = build_snapshots(api, code, f, death_rows, players, npcs)
        strat = None
        if strat_tm and strat_tm.get("encounterID") == f["encounterID"]:
            print("      野良主流の立ち位置と比較中…")
            strat = check_strat(api, code, f, strat_tm, players, npcs, abil, phase_at, snaps)
        for sn in snaps + ((strat or {}).get("snaps") or []):
            sn["floor"] = floor_url(f, sn["t"])
        dps = None
        if dps_med and not f["kill"] and dps_med.get("encounterID") == f["encounterID"]:
            print("      火力を野良クリアと比較中…")
            dps = check_dps(api, code, f, dps_med, death_rows,
                            lambda ph: phase_names.get(f["encounterID"], {}).get(ph, f"P{ph}"))

        debuff_rows = []
        for e in sorted(debuffs, key=lambda e: e["timestamp"]):
            nm = abil.get(e.get("abilityGameID"), "")
            if nm in MISTAKE_DEBUFFS and nm not in ignore:
                # 直前1秒に同じ人へ当たった攻撃 = 原因の可能性が高い
                cause = [h for h in hits_by_target[e["targetID"]]
                         if 0 <= e["timestamp"] - h["timestamp"] <= 1000]
                debuff_rows.append({
                    "pid": e["targetID"], "name": pname(e["targetID"]),
                    "kind": MISTAKE_DEBUFFS[nm], "debuff": nm,
                    "time": mmss(e["timestamp"] - f["startTime"]),
                    "phase": phase_at(f, e["timestamp"]),
                    "cause": abil.get(cause[-1].get("abilityGameID"), "?") if cause else "?",
                })

        dur = f["endTime"] - f["startTime"]
        last_phase = phase_names.get(f["encounterID"], {}).get(f.get("lastPhase"), "")
        pulls.append({
            "id": f["id"], "name": f["name"], "kill": f["kill"],
            "percent": f.get("fightPercentage"), "duration": mmss(dur),
            "last_phase": last_phase, "deaths": death_rows, "debuffs": debuff_rows,
            "snaps": snaps, "strat": strat, "dps": dps,
            "link": f"{SITE}/reports/{code}?fight={f['id']}&type=deaths",
        })
    return rep, players, pulls


def mark_mass_deaths(rows):
    """同じ死因で短時間に複数人が死んだ死亡に、その人数を "mass" として付ける。
    扇・直線の誘導ミスや塔の踏み忘れなど、死んだ本人ではなく別の人が原因のことが多い。"""
    real = [d for d in rows if not d["wipe_tail"] and not d["ability"].startswith("不明")]
    for d in real:
        group = [x for x in real if x["ability"] == d["ability"]
                 and abs(x["ts"] - d["ts"]) <= MASS_DEATH_MS]
        if len(group) >= MASS_DEATH_MIN:
            d["mass"] = len(group)


def build_snapshots(api, code, fight, rows, players, npcs):
    """立ち位置図を作る場面：巻き込み死（同時多数死）、誘導ビームでの死亡、巻き込みでない最初の死亡。
    誘導ビームの誘導者が見つかった死亡には "baited_by"（誘導者の pid）を付ける。"""
    real = [d for d in rows if not d["wipe_tail"]]
    moments = []  # (致命打の時刻, 死因ID, 死因名, 死亡行のリスト)
    for d in real:
        if any(d["kill_id"] == m[1] and abs(d["kill_ts"] - m[0]) <= MASS_DEATH_MS for m in moments):
            continue
        if d["mass"]:
            grp = [x for x in real if x["kill_id"] == d["kill_id"]
                   and abs(x["kill_ts"] - d["kill_ts"]) <= MASS_DEATH_MS]
        elif not moments or d["kill_id"] in BEAM_ABILITY_IDS:
            grp = [d]
        else:
            continue
        moments.append((max(x["kill_ts"] for x in grp), d["kill_id"], d["ability"], grp))
    snaps = []
    for t, kid, kname, grp in moments:
        dead = {x["pid"] for x in grp}
        pos, attacked = fetch_positions(api, code, fight, t, players)
        def visible_npc(k):
            return k not in players and k[0] in npcs and npcs[k[0]].get("gameID", 0) < HELPER_GAME_ID

        boss = next((k for k, _ in attacked.most_common() if k in pos and visible_npc(k)), None)
        enemies = [(k, "ボス" if k == boss else npcs[k[0]]["name"], k == boss) for k in pos
                   if visible_npc(k) and (k == boss or npcs[k[0]]["name"] in MAP_NPC_NAMES)]
        if kid in BEAM_ABILITY_IDS:
            gone = {x["pid"] for x in rows if x["ts"] < t}  # この時点で既に死んでいた人
            baiter = find_beam_baiter(pos, {x["pid"]: x["kill_src"] for x in grp},
                                      [pid for pid in players if pid not in gone])
            if baiter:
                for x in grp:
                    x["baited_by"] = baiter["pid"]
        elif len(dead) >= MASS_DEATH_MIN:
            mirrors = [k for k, _, is_boss in enemies if not is_boss]
            baiter = find_baiter(pos, mirrors, dead, players)
        else:
            baiter = None
        snaps.append({
            "t": t, "time": mmss(t - fight["startTime"]), "ability": kname, "dead": dead,
            "pos": dict(pos),
            "players": [pid for pid in players if pid in pos],
            "enemies": enemies,
            "baiter": baiter,
        })
    return snaps


def bearing(src, dst):
    """src から dst への方角（度、北=0 時計回り）。座標は y が南向きに増える。"""
    return math.degrees(math.atan2(dst[0] - src[0], -(dst[1] - src[1]))) % 360


def angle_diff(a, b):
    return abs((a - b + 180) % 360 - 180)


def find_baiter(pos, mirrors, dead, players):
    """鏡→誘導者の延長線上に死者が並んでいる組み合わせを探す。
    戻り値: {"pid", "src"(鏡のキー), "dev"(最大のずれ角), "kind"} または None"""
    last = {k: v[-1][1:] for k, v in pos.items()}
    victims = [last[d] for d in dead if d in last]
    if not victims:
        return None
    best = None
    for m in mirrors:
        for pid in players:
            if pid in dead or pid not in last:
                continue
            dist = math.dist(last[m], last[pid])
            if dist > BAIT_MAX_DIST:
                continue
            b = bearing(last[m], last[pid])
            if any(math.dist(last[m], v) < dist for v in victims):
                continue  # 死者が誘導者より鏡に近い＝延長線上ではない
            dev = max(angle_diff(b, bearing(last[m], v)) for v in victims)
            if dev <= BAIT_ANGLE_TOL and (best is None or dev < best["dev"]):
                best = {"pid": pid, "src": m, "dev": dev, "kind": "fan"}
    return best


def find_beam_baiter(pos, victims, alive):
    """誘導ビーム：発生源に一番近い生存者に向けてビームが出る。死者がその延長線上にいれば
    一番近い人を誘導者とみなす。一番近い人も死んでいる場合（本来の誘導者が不在など）は None。
    victims: {死者pid: 致命打の発生源キー}、alive: 致命打の時点で生きていた pid。
    戻り値: {"pid", "src", "off"(中心線からの最大ずれ、ヤルム), "kind"} または None"""
    last = {k: v[-1][1:] for k, v in pos.items()}
    by_src = defaultdict(list)
    for pid, src in victims.items():
        if src in last and pid in last:
            by_src[src].append(last[pid])
    best = None
    for src, vs in by_src.items():
        cands = [pid for pid in alive if pid in last]
        if not cands:
            continue
        near = min(cands, key=lambda pid: math.dist(last[src], last[pid]))
        if near in victims:
            continue
        (sx, sy), (bx, by) = last[src], last[near]
        n = math.dist((sx, sy), (bx, by))
        if n < 0.1:
            continue
        ux, uy = (bx - sx) / n, (by - sy) / n
        offs = []
        for vx, vy in vs:
            along = (vx - sx) * ux + (vy - sy) * uy
            offs.append(abs((vx - sx) * uy - (vy - sy) * ux) if along >= n else math.inf)
        off = max(offs)
        if off <= BEAM_HALF_WIDTH and (best is None or off < best["off"]):
            best = {"pid": near, "src": src, "off": off, "kind": "beam"}
    return best


# ---------------------------------------------------------------- 出力
CSS = """
body{font-family:'Segoe UI','Hiragino Sans','Yu Gothic UI',sans-serif;background:#15161b;color:#e6e6ea;
 margin:0;padding:24px;line-height:1.5}
h1{font-size:20px;margin:0 0 4px} h2{font-size:16px;margin:28px 0 8px;border-left:4px solid #7aa2f7;padding-left:8px}
.sub{color:#9a9aa5;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px;margin:6px 0}
th,td{padding:6px 8px;border-bottom:1px solid #2a2c35;text-align:left;vertical-align:top}
th{color:#9a9aa5;font-weight:600;background:#1c1d24;position:sticky;top:0}
td.n{text-align:right;font-variant-numeric:tabular-nums}
.bad{color:#ff7a85;font-weight:700} .warn{color:#f0c060} .dim{color:#6b6b78}
.kill{color:#7ee0a0;font-weight:700} .wipe{color:#ff9aa2}
details{background:#1c1d24;border-radius:8px;margin:8px 0;padding:6px 12px}
summary{cursor:pointer;padding:4px 0} a{color:#7aa2f7}
.bar{display:inline-block;height:8px;background:#ff7a85;border-radius:4px;vertical-align:middle}
.snap{margin:10px 0} .map{display:block;max-width:100%;height:auto;border-radius:8px;margin:6px 0}
h3.st{font-size:14px;margin:14px 0 4px}
.tag{display:inline-block;font-size:11px;padding:0 6px;border-radius:4px;background:#2a2c35;margin-left:4px}
"""


def esc(s):
    return html.escape(str(s))


TANKS = {"Paladin", "Warrior", "DarkKnight", "Gunbreaker"}
HEALERS = {"WhiteMage", "Scholar", "Astrologian", "Sage"}


def role_color(sub):
    return "#5b8def" if sub in TANKS else "#4fc27a" if sub in HEALERS else "#e0606c"


def render_snapshot(snap, players, checks=()):
    """致命打の瞬間の立ち位置を SVG で描く（上が北）。
    点 = 致命打時点の位置、◆ = ボスと鏡・砂時計。
    checks（同じ瞬間の立ち位置の比較）があれば、その担当位置（点線の〇）とずれた人（黄色の輪・線）を重ねる。"""
    pos = snap["pos"]
    last = {aid: v[-1] for aid, v in pos.items()}
    shown = snap["players"] + [aid for aid, _, _ in snap["enemies"]]
    if not shown:
        return "<div class='sub'>座標データがありません</div>"
    cx, cy = 100.0, 100.0  # 絶・零式のフィールド中心
    exp = dict(snap.get("expected") or {})   # 野良主流の担当位置（クリアログの中央値）
    flagged = {f["pid"] for c in checks for f in c["flags"]}
    if checks:
        exp = {}
        for c in sorted(checks, key=lambda c: -len(c["flags"])):   # ずれた人の担当位置は、ずれが出た比較のものを使う
            for pid, e in zip(c["pids"], c["expected"]):
                if pid not in exp or (pid in flagged and any(f["pid"] == pid for f in c["flags"])):
                    exp[pid] = e
    extra = [p for c in checks for v in c.get("anchors", {}).values() for p in v]
    half = max([20.0] + [max(abs(last[a][1] - cx), abs(last[a][2] - cy)) + 3 for a in shown]
               + [max(abs(x - cx), abs(y - cy)) + STRAT_CIRCLE_R + 1 for x, y, _ in exp.values()])
    W = 460
    k = W / (2 * half)
    X = lambda x: (x - cx + half) * k
    Y = lambda y: (y - cy + half) * k
    g = [f"<svg viewBox='0 0 {W} {W}' width='{W}' height='{W}' class='map' role='img' "
         f"aria-label='{esc(snap['time'])} {esc(snap['ability'])} 時点の立ち位置'>",
         f"<rect width='{W}' height='{W}' fill='#101116'/>",
         floor_svg(snap.get("floor"), X, Y, k), waymark_svg(X, Y, k),
         f"<circle cx='{X(cx):.1f}' cy='{Y(cy):.1f}' r='{20 * k:.1f}' fill='none' stroke='#2f3240'/>",
         f"<line x1='{X(cx):.1f}' y1='0' x2='{X(cx):.1f}' y2='{W}' stroke='#22242e'/>",
         f"<line x1='0' y1='{Y(cy):.1f}' x2='{W}' y2='{Y(cy):.1f}' stroke='#22242e'/>",
         f"<text x='{X(cx) + 4:.1f}' y='14' fill='#6b6b78' font-size='12'>N</text>"]
    for aid, name, is_boss in snap["enemies"]:
        _, x, y = last[aid]
        col, sz = ("#b48cf2", 14) if is_boss else ("#7fd4f0", 10)
        g.append(f"<rect x='{X(x) - sz / 2:.1f}' y='{Y(y) - sz / 2:.1f}' width='{sz}' height='{sz}' "
                 f"transform='rotate(45 {X(x):.1f} {Y(y):.1f})' fill='{col}'><title>{esc(name)}</title></rect>")
    for x, y in extra:
        g.append(f"<rect x='{X(x) - 5:.1f}' y='{Y(y) - 5:.1f}' width='10' height='10' "
                 f"transform='rotate(45 {X(x):.1f} {Y(y):.1f})' fill='#7fd4f0' opacity='.8'/>")
    for pid, (ex, ey, _) in exp.items():
        if pid not in players:
            continue
        g.append(f"<circle cx='{X(ex):.1f}' cy='{Y(ey):.1f}' r='{STRAT_CIRCLE_R * k:.1f}' fill='none' stroke='#fff' stroke-width='1.5' "
                 f"stroke-dasharray='3 3' opacity='{1 if pid in flagged else .55}'>"
                 f"<title>{esc(players[pid]['name'])} の担当位置（野良主流）</title></circle>")
    for pid in flagged:
        if pid in pos and pid in exp:
            _, x, y = pos[pid][-1]
            ex, ey, _ = exp[pid]
            g.append(f"<line x1='{X(x):.1f}' y1='{Y(y):.1f}' x2='{X(ex):.1f}' y2='{Y(ey):.1f}' stroke='#f0c060' stroke-width='1.5'/>")
    bt = snap.get("baiter")
    for pid in snap["players"]:
        a = players[pid]
        job = JOBS.get(a["subType"], a["subType"])
        _, x, y = pos[pid][-1]
        dead = pid in snap["dead"]
        g.append(f"<g><title>{esc(a['name'])}（{esc(job)}）{'・死亡' if dead else ''} x={x:.1f} y={y:.1f}</title>"
                 + (f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='{17 if dead else 13.5}' fill='none' stroke='#f0c060' "
                    f"stroke-width='2.5'/>" if pid in flagged else "")
                 + (f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='13.5' fill='none' stroke='#ff3b4e' "
                    f"stroke-width='2.5'/>" if dead else "")
                 + f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='10' fill='{role_color(a['subType'])}' "
                 f"stroke='#101116' stroke-width='1.5'/>"
                 f"<text x='{X(x):.1f}' y='{Y(y) + 4.5:.1f}' text-anchor='middle' fill='#fff' "
                 f"font-size='12' font-weight='700'>{esc(job[:1])}</text></g>")
    g.append("</svg>")
    legend = ("<div class='sub'>● 青=タンク 緑=ヒーラー 赤=DPS（文字はジョブの頭文字）／ 赤い輪=この攻撃で死亡 ／ "
              + ("黄色の輪=立ち位置のずれ（黄線で担当位置とつなぐ）／ " if flagged else "")
              + "◆紫=ボス ◆水色=鏡・砂時計など ／ "
              + ("点線の〇=野良主流の担当位置（クリアした人の中央値）／ " if exp else "")
              + "上が北。点にカーソルを合わせると名前と座標</div>")
    bt_txt = ""
    if bt:
        a = players[bt["pid"]]
        why = (f"鏡→本人の延長線から死者が最大{bt['dev']:.0f}°以内" if bt["kind"] == "fan" else
               f"ビームの発生源に一番近く、その延長線上（最大{bt['off']:.1f}ヤルムのずれ）に死者")
        bt_txt = (f" ／ 誘導者の可能性：<b class='bad'>{esc(a['name'])}（{esc(JOBS.get(a['subType'], ''))}）</b>"
                  f"<span class='dim'>（{why}）</span>")
    mechs = "".join(f" ／ {esc(c['mech'])}" for c in checks if c["mech"] != snap["ability"])
    return (f"<h3 class='st'>{esc(snap['time'])} {esc(snap['ability'])}{mechs}</h3>"
            f"<div class='snap'><div>この瞬間の立ち位置{bt_txt}</div>"
            + "".join(g) + legend + "</div>")


def render(rep, code, players, pulls):
    kills = sum(p["kill"] for p in pulls)

    h = [f"<!DOCTYPE html><html lang='ja'><head><meta charset='utf-8'><title>ミス解析 - {esc(rep['title'])}</title>"
         f"<style>{CSS}</style></head><body>"]
    h.append(f"<h1>ミス解析：{esc(rep['title'])}</h1>")
    h.append(f"<div class='sub'>{len(pulls)} プル（クリア {kills}）・"
             f"<a href='{SITE}/reports/{code}' target='_blank'>FF Logsで開く</a>・"
             f"全滅確定後{WIPE_TAIL_MS // 1000}秒以内の死亡は「全滅時」、"
             f"同じ攻撃で{MASS_DEATH_MS // 1000}秒以内に{MASS_DEATH_MIN}人以上死んだものは"
             f"「巻き込み死」（誘導ミス等、原因が別の人の可能性）として別集計。"
             f"誘導ビームの延長線上で死んだ人も巻き込み死に数え、ビームを誘導した人を「誘導者の可能性」に出す</div>")


    # プル別
    h.append("<h2>プル別</h2>")
    for p in pulls:
        real = [d for d in p["deaths"] if not d["wipe_tail"]]
        res = "<span class='kill'>クリア</span>" if p["kill"] else \
            f"<span class='wipe'>全滅</span> {esc(p['last_phase'])} 残り{p['percent']:.1f}%" if p["percent"] is not None else "全滅"
        if real and real[0]["mass"]:
            bt = next((sn["baiter"] for sn in p.get("snaps") or [] if sn.get("baiter")), None)
            first = (f" ／ 最初の死亡：<b>{real[0]['mass']}人同時</b>（{esc(real[0]['phase'])} {esc(real[0]['ability'])}）"
                     + (f" ／ 誘導者の可能性：<b class='bad'>{esc(players[bt['pid']]['name'])}</b>"
                        f"（{esc(JOBS.get(players[bt['pid']]['subType'], ''))}）" if bt else
                        "<span class='tag'>巻き込み：誘導・立ち位置ミスの可能性</span>"))
        elif real and real[0]["baited_by"]:
            b = players[real[0]["baited_by"]]
            first = (f" ／ 最初の死亡：<b>{esc(real[0]['name'])}</b>（{esc(real[0]['phase'])} {esc(real[0]['ability'])}）"
                     "<span class='tag'>誘導ビームの巻き込み</span>"
                     f" ／ 誘導者の可能性：<b class='bad'>{esc(b['name'])}</b>（{esc(JOBS.get(b['subType'], ''))}）")
        elif real:
            first = f" ／ 最初の死亡：<b>{esc(real[0]['name'])}</b>（{esc(real[0]['phase'])} {esc(real[0]['ability'])}）"
        else:
            first = ""
        st = p.get("strat")
        if st and st["rows"]:
            c = Counter(r["name"] for r in st["rows"])
            first += " ／ 立ち位置ずれ：" + "、".join(f"{esc(n)}×{k}" for n, k in c.most_common(3))
        h.append(f"<details><summary>#{p['id']} {res}（{p['duration']}）{first}</summary>")
        h.append(f"<div class='sub'><a href='{p['link']}' target='_blank'>このプルをFF Logsで見る</a></div>")
        moments, rest = build_moments(p)
        for m in moments:
            h.append(render_moment(m, players))
        if rest:
            h.append("<h3 class='st'>そのほかの死亡</h3>" if moments else "")
            h.append(render_deaths(rest, players))
        if p["debuffs"]:
            h.append("<h3 class='st'>ミスのデバフ</h3>")
            h.append("<table><tr><th>時間</th><th>フェーズ</th><th>対象</th><th>デバフ</th><th>直前の被弾（原因候補）</th></tr>")
            for b in p["debuffs"]:
                h.append(f"<tr><td>{b['time']}</td><td>{esc(b['phase'])}</td><td>{esc(b['name'])}</td>"
                         f"<td>{esc(b['debuff'])}</td><td>{esc(b['cause'])}</td></tr>")
            h.append("</table>")
        if not p["deaths"] and not p["debuffs"]:
            h.append("<div class='sub'>死亡・ミスデバフなし</div>")
        if p.get("dps"):
            h.append(render_dps(p["dps"]))
        if st and st.get("mechs"):
            h.append(render_mechs(st["mechs"], players))
        h.append("</details>")
    h.append("<p class='sub'>※ 死亡と「被ダメージ上昇」「ダメージ低下」から機械的に判定しています。"
             "処理上わざと付くデバフや、他人のミスに巻き込まれた死亡も含まれるので、最終判断はプル別の詳細で確認してください。</p>")
    h.append("</body></html>")
    return "".join(h)


def build_moments(p):
    """死亡の瞬間（立ち位置図）と、近い時刻の立ち位置の比較を1つの「瞬間」にまとめる。
    戻り値: ([{"t", "snap", "checks", "deaths", "rows", "groups"}], どの瞬間にも入らない死亡)"""
    st = p.get("strat") or {}
    moments = [{"t": sn["t"], "snap": sn, "checks": [], "deaths": [], "rows": [], "groups": []} for sn in p.get("snaps") or []]
    for c in st.get("snaps") or []:
        near = [m for m in moments if m["snap"] and abs(m["t"] - c["t"]) <= MOMENT_MS]
        if near:
            min(near, key=lambda m: abs(m["t"] - c["t"]))["checks"].append(c)
        else:
            moments.append({"t": c["t"], "snap": None, "checks": [c], "deaths": [], "rows": [], "groups": []})
    moments.sort(key=lambda m: m["t"])
    for r in st.get("rows") or []:
        m = next((m for m in moments if any(c["t"] == r["t"] for c in m["checks"])), None)
        if m:
            m["rows"].append(r)
    for g in st.get("groups") or []:
        m = min(moments, key=lambda m: abs(m["t"] - g["t"]), default=None)
        if m and abs(m["t"] - g["t"]) <= MOMENT_MS:
            m["groups"].append(g)
        else:
            moments.append({"t": g["t"], "snap": None, "checks": [], "deaths": [], "rows": [], "groups": [g]})
    moments.sort(key=lambda m: m["t"])
    rest = []
    for d in p["deaths"]:
        # 図に描いた死亡はその瞬間に。そうでなければ、致命打が一番近い瞬間（MOMENT_MS 以内）に入れる（全滅時の死亡も）
        m = next((m for m in moments if m["snap"] and d["pid"] in m["snap"]["dead"]
                  and abs(m["t"] - d["kill_ts"]) <= MOMENT_MS), None)
        if m is None:
            near = [m for m in moments if abs(d["kill_ts"] - m["t"]) <= MOMENT_MS]
            m = min(near, key=lambda m: abs(d["kill_ts"] - m["t"])) if near else None
        (m["deaths"] if m else rest).append(d)
    return moments, rest


def death_tag(d, players):
    return ("<span class='tag'>全滅時</span>" if d["wipe_tail"] else
            f"<span class='tag'>巻き込み（{d['mass']}人同時）</span>" if d["mass"] else
            f"<span class='tag'>誘導ビームの巻き込み（誘導：{esc(players[d['baited_by']]['name'])}）</span>"
            if d["baited_by"] else "")


def death_hits(d):
    return "<br>".join(f"{esc(x['time'])} {esc(x['ability'])} {x['amount']:,}"
                       + (f" <span class='bad'>(超過{x['overkill']:,})</span>" if x["overkill"] else "")
                       for x in d["hits"]) or "<span class='dim'>なし</span>"


def render_deaths(deaths, players):
    h = ["<table><tr><th>#</th><th>時間</th><th>フェーズ</th><th>死亡者</th><th>死因</th><th>直前の被弾（最大3件）</th></tr>"]
    for d in deaths:
        cls = "dim" if d["wipe_tail"] else ""
        h.append(f"<tr class='{cls}'><td class='n'>{d['n']}</td><td>{d['time']}</td><td>{esc(d['phase'])}</td>"
                 f"<td>{esc(d['name'])}{death_tag(d, players)}</td><td>{esc(d['ability'])}</td><td>{death_hits(d)}</td></tr>")
    h.append("</table>")
    return "".join(h)


def strat_what(r):
    return (esc(r["msg"]) if r.get("msg") else
            f"担当位置から {r['dev']:.1f} ヤルム（クリアでは {r['lim']:.1f} 以内）" if r["kind"] == "pos" else
            f"誘導位置（回転方向に合った側）から {r['dev']:.1f} ヤルム（クリアでは {r['lim']:.1f} 以内）"
            if r["kind"] == "bait" else
            f"普段は{stratpos.ROLE_NAMES[r['slot_role']]}が立つ位置にいた（担当違いの可能性）")


def group_what(g):
    why = ("担当（タンク・ヒーラー／DPS）の配置が逆" if g["role"] >= g["n"] / 2 else
           "デバフごとの担当の配置が違う" if g.get("debuff", 0) >= g["n"] / 2 else "全体の位置が大きく違う")
    return (f"{g['n']}人がクリアログと違う位置（{why}。方式の違いか全体の崩れの可能性があるため、"
            "個人のずれには数えていません）")


def render_moment(m, players):
    """1つの瞬間：立ち位置図1枚と、その瞬間の死亡・判定の表"""
    h = []
    if m["snap"]:
        h.append(render_snapshot(m["snap"], players, m["checks"]))
    elif m["checks"]:
        h.append(render_strat_map(m["checks"][0], players))
    else:
        h.append(f"<div class='snap'><div><b>{esc(m['groups'][0]['time'])} {esc(m['groups'][0]['mech'])}</b></div></div>")
    rows = []
    for d in m["deaths"]:
        rows.append((d["ts"], d["time"], f"{esc(d['name'])}{death_tag(d, players)}",
                     f"死亡：{esc(d['ability'])}<div class='dim'>{death_hits(d)}</div>"))
    for r in m["rows"]:
        a = players[r["pid"]]
        rows.append((r["t"], r["time"], f"{esc(a['name'])}（{esc(JOBS.get(a['subType'], a['subType']))}）",
                     f"{esc(r['mech'])}：{strat_what(r)}"))
    for g in m["groups"]:
        rows.append((g["t"], g["time"], "<span class='tag'>全体</span>", f"{esc(g['mech'])}：{group_what(g)}"))
    if rows:
        h.append("<table><tr><th>時間</th><th>プレイヤー</th><th>内容</th></tr>")
        for _, tm, who, what in sorted(rows, key=lambda x: x[0]):
            h.append(f"<tr><td>{tm}</td><td>{who}</td><td>{what}</td></tr>")
        h.append("</table>")
    return "".join(h)


def render_dps(dps):
    """フェーズごとの rDPS を野良クリアの中央値と比べた表（プレイヤー×フェーズ）"""
    names = []
    for w in dps:
        for r in w["rows"]:
            if r["name"] not in [n for n, _ in names]:
                names.append((r["name"], r["job"]))
    h = ["<h3 class='st'>火力（野良クリアの中央値との比較）</h3>"
         "<div class='sub'>フェーズごとの rDPS と、野良クリアの同じジョブ・同じフェーズの rDPS の中央値の比。"
         "最後のフェーズは、そのフェーズで最初に誰かが倒れた時点までの値で、野良クリアの同じ秒数までの中央値と比べる。"
         "† はそのフェーズで倒れた人。</div><table><tr><th>プレイヤー</th><th>ジョブ</th>"]
    for w in dps:
        head = w["phase"].split(":")[0]
        if w["partial"]:
            head += f"（開始から{w['sec']:.0f}秒）"
        h.append(f"<th>{esc(head)}</th>")
    h.append("</tr>")
    for name, job in names:
        h.append(f"<tr><td>{esc(name)}</td><td>{esc(JOBS.get(job, job))}</td>")
        for w in dps:
            r = next((x for x in w["rows"] if x["name"] == name), None)
            if not r:
                h.append("<td class='dim'>-</td>")
                continue
            if r["ratio"] is None:
                h.append(f"<td class='n dim'>{r['rdps']:,.0f}（比較なし）</td>")
                continue
            cls = "bad" if r["ratio"] < DPS_BAD else "warn" if r["ratio"] < DPS_WARN else ""
            h.append(f"<td class='n {cls}'>{r['rdps']:,.0f}（{r['ratio'] * 100:.0f}%）{'†' if r['died'] else ''}</td>")
        h.append("</tr>")
    h.append("</table>")
    return "".join(h)


def render_strat_map(r, players):
    """立ち位置ずれの図：点=実際の位置、点線の〇=野良主流（クリアログ）での担当位置（全員分）"""
    flagged = {f["pid"]: f for f in r["flags"]}
    pts = dict(zip(r["pids"], r["pts"]))
    exp = dict(zip(r["pids"], r["expected"]))
    anc = [p for v in r["anchors"].values() for p in v]
    allp = list(pts.values()) + [(x + STRAT_CIRCLE_R, y + STRAT_CIRCLE_R) for x, y, _ in exp.values()] \
        + [(x - STRAT_CIRCLE_R, y - STRAT_CIRCLE_R) for x, y, _ in exp.values()] + anc
    cx, cy = 100.0, 100.0
    half = max([20.0] + [max(abs(x - cx), abs(y - cy)) + 3 for x, y in allp])
    W = 360
    k = W / (2 * half)
    X = lambda x: (x - cx + half) * k
    Y = lambda y: (y - cy + half) * k
    names = "、".join(esc(players[p]["name"]) for p in flagged)
    g = [f"<svg viewBox='0 0 {W} {W}' width='{W}' height='{W}' class='map' role='img' "
         f"aria-label='{esc(r['time'])} {esc(r['mech'])} の立ち位置'>",
         f"<rect width='{W}' height='{W}' fill='#101116'/>",
         floor_svg(r.get("floor"), X, Y, k), waymark_svg(X, Y, k),
         f"<circle cx='{X(cx):.1f}' cy='{Y(cy):.1f}' r='{20 * k:.1f}' fill='none' stroke='#2f3240'/>",
         f"<line x1='{X(cx):.1f}' y1='0' x2='{X(cx):.1f}' y2='{W}' stroke='#22242e'/>",
         f"<line x1='0' y1='{Y(cy):.1f}' x2='{W}' y2='{Y(cy):.1f}' stroke='#22242e'/>",
         f"<text x='{X(cx) + 4:.1f}' y='14' fill='#6b6b78' font-size='12'>N</text>"]
    for x, y in anc:
        g.append(f"<rect x='{X(x) - 5:.1f}' y='{Y(y) - 5:.1f}' width='10' height='10' "
                 f"transform='rotate(45 {X(x):.1f} {Y(y):.1f})' fill='#7fd4f0' opacity='.8'/>")
    for pid, (ex, ey, _) in exp.items():
        g.append(f"<circle cx='{X(ex):.1f}' cy='{Y(ey):.1f}' r='{STRAT_CIRCLE_R * k:.1f}' fill='none' stroke='#fff' stroke-width='1.5' "
                 f"stroke-dasharray='3 3' opacity='{1 if pid in flagged else .55}'>"
                 f"<title>{esc(players[pid]['name'])} の担当位置（野良主流）</title></circle>")
    for pid in flagged:
        (x, y), (ex, ey, _) = pts[pid], exp[pid]
        g.append(f"<line x1='{X(x):.1f}' y1='{Y(y):.1f}' x2='{X(ex):.1f}' y2='{Y(ey):.1f}' stroke='#f0c060' stroke-width='1.5'/>")
    for pid, (x, y) in pts.items():
        a = players[pid]
        job = JOBS.get(a["subType"], a["subType"])
        g.append(f"<g><title>{esc(a['name'])}（{esc(job)}） x={x:.1f} y={y:.1f}</title>"
                 + (f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='13.5' fill='none' stroke='#f0c060' stroke-width='2.5'/>"
                    if pid in flagged else "")
                 + f"<circle cx='{X(x):.1f}' cy='{Y(y):.1f}' r='10' fill='{role_color(a['subType'])}' stroke='#101116' stroke-width='1.5'/>"
                 f"<text x='{X(x):.1f}' y='{Y(y) + 4.5:.1f}' text-anchor='middle' fill='#fff' font-size='12' "
                 f"font-weight='700'>{esc(job[:1])}</text></g>")
    g.append("</svg>")
    type_txt = f"（型{r['type']}）" if isinstance(r["type"], int) else ""
    return (f"<h3 class='st'>{esc(r['time'])} {esc(r['mech'])}</h3><div class='snap'><div>この瞬間の立ち位置{type_txt}（ずれ：{names}）</div>"
            + "".join(g) + "<div class='sub'>● 実際の位置（黄色の輪=ずれた人）／ 点線の〇=野良主流の担当位置（クリアした人の中央値。"
            "黄線でずれた人とつなぐ）／ "
            "◆ ギミックのオブジェクト ／ 上が北</div></div>")


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else input("FF Logs のURLを貼り付けて Enter: ")
    code, fight_sel = parse_url(url)
    cfg = load_config()
    api = Api(get_token(cfg["client_id"], cfg["client_secret"]))
    rep, players, pulls = analyze(api, code, fight_sel, cfg)
    out = HERE / "reports" / f"miss_{code}{'_' + fight_sel if fight_sel else ''}.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(render(rep, code, players, pulls), encoding="utf-8")
    print(f"\nレポートを保存しました: {out}")
    webbrowser.open(out.as_uri())


if __name__ == "__main__":
    main()
