#!/usr/bin/env python3
"""
野良主流の立ち位置テンプレートをクリアログから学習する（stratpos.py を参照）。

使い方:
    python strat_learn.py <URL> [<URL> ...] [--out strat_templates.json]

URL は次のどちらでも可（混ぜてもよい）:
  - FF Logs のキャラクターページ（例: https://ja.fflogs.com/character/jp/pandaemonium/goki%20bushi?zone=65&boss=1079）
    → そのキャラのそのボスのクリア（ランキングに載っているもの）を全部使う
  - レポートの URL（?fight=12 付きならそのプル、無ければそのレポート内のクリア全部）

流れ: クリアのイベントを取得（cache/ に保存）→ チェックポイントごとに型を学習 →
4分割の交差検証で「クリアなのにずれが出やすいチェックポイント」を除く → JSON に保存。
"""
import argparse
import gzip
import json
import multiprocessing
import re
import sys
import time
import urllib.parse
from collections import Counter
from pathlib import Path

import fru_miss as F
import stratpos as S

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
DEFAULT_ENCOUNTER = 1079   # 絶もうひとつの未来（FRU）
CV_FOLDS = 4
CV_MAX_RATE = 0.15   # 交差検証で、クリアのこの割合より多くでずれが出たチェックポイントは使わない
CV_MIN_EVAL = 4      # 交差検証でこれ未満しか評価できなかったチェックポイントは使わない

ALL_EVENTS_Q = """
query($code:String!,$f:[Int]!,$s:Float!,$e:Float!){ reportData{ report(code:$code){
  events(fightIDs:$f,startTime:$s,endTime:$e,limit:10000,includeResources:true){ data nextPageTimestamp }}}}"""
FIGHTS_Q = """
query($code:String!){ reportData{ report(code:$code){
  fights(killType:Encounters){ id encounterID startTime endTime kill }
  masterData(translate:true){ actors(type:"Player"){ id name subType }
    npcs: actors(type:"NPC"){ id name gameID } abilities{ gameID name } } }}}"""
CHAR_Q = """
query($n:String!,$s:String!,$r:String!,$e:Int!){ characterData{ character(name:$n,serverSlug:$s,serverRegion:$r){
  name encounterRankings(encounterID:$e) }}}"""


def resolve(api, url):
    """URL → [(レポートコード, fightID)]"""
    m = re.search(r"/character/([a-z]+)/([^/?#]+)/([^/?#]+)", url)
    if m:
        region, server, name = (urllib.parse.unquote(x) for x in m.groups())
        b = re.search(r"boss=(\d+)", url)
        enc = int(b.group(1)) if b else DEFAULT_ENCOUNTER
        ch = api.gql(CHAR_Q, {"n": name, "s": server, "r": region.upper(), "e": enc})["characterData"]["character"]
        if not ch:
            sys.exit(f"キャラクターが見つかりません: {url}")
        ranks = (ch["encounterRankings"] or {}).get("ranks") or []
        print(f"  {ch['name']}: クリア {len(ranks)} 件")
        return [(r["report"]["code"], r["report"]["fightID"]) for r in ranks]
    code, sel = F.parse_url(url)
    rep = api.gql(FIGHTS_Q, {"code": code})["reportData"]["report"]
    fights = [f for f in rep["fights"] if f["kill"]]
    if sel and sel != "last":
        fights = [f for f in rep["fights"] if f["id"] == int(sel)]
    return [(code, f["id"]) for f in fights]


def fetch(api, code, fid):
    """1プル分の全イベント（座標つき）を取得。cache/ にあればそれを使う"""
    path = CACHE / f"{code}_{fid}.json.gz"
    if path.exists():
        return json.load(gzip.open(path, "rt", encoding="utf-8"))
    rep = api.gql(FIGHTS_Q, {"code": code})["reportData"]["report"]
    f = next(x for x in rep["fights"] if x["id"] == fid)
    ev, s = [], f["startTime"]
    while s is not None:
        d = api.gql(ALL_EVENTS_Q, {"code": code, "f": [fid], "s": s, "e": f["endTime"]})
        e = d["reportData"]["report"]["events"]
        ev += e["data"]
        s = e.get("nextPageTimestamp")
    data = {"fight": f, "master": rep["masterData"], "events": ev}
    CACHE.mkdir(exist_ok=True)
    json.dump(data, gzip.open(path, "wt", encoding="utf-8"))
    return data


def to_run(data):
    players = {a["id"]: a for a in data["master"]["actors"] if a["subType"] not in ("LimitBreak", "Unknown")}
    npcs = {a["id"]: a for a in data["master"]["npcs"]}
    return S.Run(data["events"], players, npcs, data["fight"]["startTime"])


# multiprocessing（fork）用。Windows では使わず順番に処理する
RUNS, NAMES = [], {}


def _learn_one(args):
    key, hits = args
    return S.learn_checkpoint(key, hits, RUNS, NAMES)


def learn(run_ids, pool, verbose=False):
    items = S.checkpoint_keys([RUNS[i] for i in run_ids], NAMES)
    # checkpoint_keys は渡したリストでの番号を返すので、全体の番号に戻す
    items = [(k, [(run_ids[ri], t) for ri, t in v]) for k, v in items]
    res = pool.map(_learn_one, items, chunksize=1) if pool else [_learn_one(x) for x in items]
    cps = []
    for cp, log in res:
        if verbose:
            print("   ", log)
        if cp:
            cps.append(cp)
    return {"checkpoints": cps}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("urls", nargs="*")
    ap.add_argument("--sources", help="前回のテンプレート JSON の sources（クリアの一覧）をそのまま使う（cache/ にあれば API を使わない）")
    ap.add_argument("--out", default=str(HERE / "strat_templates.json"))
    ap.add_argument("--label", default="", help="テンプレートの説明（例: ぬけまる式・野良クリアから）")
    a = ap.parse_args()

    class LazyApi:   # キャッシュだけで足りるときはトークンを取らない
        _api = None

        def gql(self, *args):
            if not self._api:
                cfg = F.load_config()
                self._api = F.Api(F.get_token(cfg["client_id"], cfg["client_secret"]))
            return self._api.gql(*args)

    api = LazyApi()
    targets = []
    if a.sources:
        prev = json.loads(Path(a.sources).read_text(encoding="utf-8"))
        targets = [(c, int(f)) for c, f in (x.split("#") for x in prev["sources"])]
        a.label = a.label or prev.get("label", "")
    if not a.urls and not targets:
        ap.error("URL か --sources を指定してください")
    if a.urls:
        print("クリアを探しています…")
    for u in a.urls:
        for t in resolve(api, u):
            if t not in targets:
                targets.append(t)
    if len(targets) < S.MIN_SUPPORT * 2:
        sys.exit(f"クリアが {len(targets)} 件しかありません（{S.MIN_SUPPORT * 2} 件以上必要）")
    encs = Counter()
    for i, (code, fid) in enumerate(targets, 1):
        print(f"  [{i}/{len(targets)}] {code} #{fid} を取得中…")
        d = fetch(api, code, fid)
        encs[d["fight"]["encounterID"]] += 1
        RUNS.append(to_run(d))
        for ab in d["master"]["abilities"]:
            NAMES.setdefault(ab["gameID"], ab["name"])
    enc = encs.most_common(1)[0][0]

    use_fork = "fork" in multiprocessing.get_all_start_methods()
    pool = multiprocessing.get_context("fork").Pool() if use_fork else None
    t0 = time.time()
    print("学習中（全クリア）…")
    full = learn(list(range(len(RUNS))), pool, verbose=True)

    print(f"交差検証中（{CV_FOLDS}分割）…")
    ev, fl = Counter(), Counter()
    for k in range(CV_FOLDS):
        train = [i for i in range(len(RUNS)) if i % CV_FOLDS != k]
        tm = learn(train, pool)
        for i in range(len(RUNS)):
            if i % CV_FOLDS != k:
                continue
            for r in S.check_run(tm, RUNS[i]):
                key = (r["cp"]["ability"], r["cp"]["occurrence"])
                ev[key] += 1
                fl[key] += bool(r["flags"] or r["group_flags"])
    if pool:
        pool.close()

    kept = []
    for cp in full["checkpoints"]:
        key = (cp["ability"], cp["occurrence"])
        cp["cv"] = [fl[key], ev[key]]
        # 専用の判定があるギミック（照合では外す）は、立ち位置図の担当位置のために残す
        ok = cp["ability"] in S.TEMPLATE_SKIP_IDS or (ev[key] >= CV_MIN_EVAL and fl[key] / ev[key] <= CV_MAX_RATE)
        print(f"    {'採用' if ok else '除外'} {cp['time']:7.1f}s {cp['name']}#{cp['occurrence']}"
              f"  交差検証でずれが出たクリア {fl[key]}/{ev[key]}")
        if ok:
            kept.append(cp)
    out = {
        "encounterID": enc,
        "label": a.label,
        "created": time.strftime("%Y-%m-%d"),
        "clears": len(RUNS),
        "sources": [f"{c}#{f}" for c, f in targets],
        "checkpoints": kept,
    }
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"\nチェックポイント {len(kept)}/{len(full['checkpoints'])} を採用（{time.time() - t0:.0f}秒）")
    print(f"保存しました: {a.out}")


if __name__ == "__main__":
    main()
