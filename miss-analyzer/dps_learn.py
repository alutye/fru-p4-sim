#!/usr/bin/env python3
"""
野良クリアのジョブ別・フェーズ別 rDPS の中央値を作る（fru_miss.py / Web版の「火力」の比較に使う）。

使い方:
    python dps_learn.py [--sources strat_templates.json] [--out dps_medians.json]

--sources のテンプレート JSON にあるクリア（"レポート#プル"）を使う。フェーズごとに FF Logs の
ダメージ表（rDPS）を取り、そのフェーズの開始から次のフェーズの開始（最後のフェーズは討伐）までの
rDPS（FF Logs と同じく、ボスに攻撃できない時間を除いた時間で割る）を、ジョブ・フェーズごとに中央値にする。取得した表は cache/ に保存する。
"""
import argparse
import gzip
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

import fru_miss as F

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
STEP_MS = 30000   # フェーズの途中（全滅したフェーズ）と比べるため、開始からこの間隔ごとの rDPS も取る

FIGHT_Q = """
query($code:String!,$f:[Int]!){ reportData{ report(code:$code){
  fights(fightIDs:$f){ id encounterID startTime endTime kill phaseTransitions{ id startTime } }
  phases{ encounterID phases{ id name } } }}}"""
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sources", default=str(HERE / "strat_templates.json"))
    ap.add_argument("--out", default=str(HERE / "dps_medians.json"))
    a = ap.parse_args()
    src = json.loads(Path(a.sources).read_text(encoding="utf-8"))
    targets = [(c, int(f)) for c, f in (x.split("#") for x in src["sources"])]
    cfg = F.load_config()
    api = F.Api(F.get_token(cfg["client_id"], cfg["client_secret"]))
    vals = defaultdict(list)     # (フェーズid, ジョブ) -> [rDPS]
    curve = defaultdict(lambda: defaultdict(list))   # (フェーズid, ジョブ) -> {開始からの ms: [rDPS]}
    names, enc = {}, None
    for i, (code, fid) in enumerate(targets, 1):
        path = CACHE / f"dps2_{code}_{fid}.json.gz"   # dps2：ダウンタイムを除いた rDPS
        data = json.load(gzip.open(path, "rt", encoding="utf-8")) if path.exists() else None
        if data and "steps" not in data:
            print(f"  [{i}/{len(targets)}] {code} #{fid} の途中の rDPS を取得中…")
            data["steps"] = [[ph, [[k, F.rdps_table(api, code, fid, s, s + k)] for k in range(STEP_MS, e - s, STEP_MS)]]
                             for ph, s, e, _ in data["windows"]]
            json.dump(data, gzip.open(path, "wt", encoding="utf-8"))
        if not data:
            print(f"  [{i}/{len(targets)}] {code} #{fid} を取得中…")
            r = api.gql(FIGHT_Q, {"code": code, "f": [fid]})["reportData"]["report"]
            f = r["fights"][0]
            data = {"encounterID": f["encounterID"], "kill": f["kill"],
                    "phases": {str(p["id"]): p["name"] for x in r.get("phases") or [] if x["encounterID"] == f["encounterID"]
                               for p in x["phases"]},
                    "windows": [[ph, s, e, F.rdps_table(api, code, fid, s, e)] for ph, s, e in F.phase_windows(f)]}
            data["steps"] = [[ph, [[k, F.rdps_table(api, code, fid, s, s + k)] for k in range(STEP_MS, e - s, STEP_MS)]]
                             for ph, s, e, _ in data["windows"]]
            CACHE.mkdir(exist_ok=True)
            json.dump(data, gzip.open(path, "wt", encoding="utf-8"))
        if not data["kill"]:
            continue
        enc = enc or data["encounterID"]
        names.update(data["phases"])
        for ph, s, e, rows in data["windows"]:
            for _, job, v in rows:
                vals[(str(ph), job)].append(v)
        for ph, steps in data["steps"]:
            for k, rows in steps:
                for _, job, v in rows:
                    curve[(str(ph), job)][k].append(v)
    out = {"encounterID": enc, "created": time.strftime("%Y-%m-%d"), "clears": len(targets),
           "label": src.get("label", ""), "phases": {}}
    for (ph, job), v in sorted(vals.items()):
        p = out["phases"].setdefault(ph, {"name": names.get(ph, f"P{ph}"), "jobs": {}})
        p["jobs"][job] = {"median": round(statistics.median(v)), "n": len(v),
                          # フェーズの開始から k 秒までの rDPS の中央値 [[秒, 中央値, 件数]]
                          "curve": [[k // 1000, round(statistics.median(x)), len(x)]
                                    for k, x in sorted(curve[(ph, job)].items())]}
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for ph, p in out["phases"].items():
        print(p["name"], ", ".join(f"{j}:{x['median']}({x['n']})" for j, x in sorted(p["jobs"].items())))
    print(f"保存しました: {a.out}")


if __name__ == "__main__":
    main()
