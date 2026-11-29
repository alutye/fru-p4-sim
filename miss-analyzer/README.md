# FF Logs ミス解析ツール（絶エデン向け）

FF Logs のレポートURLを貼ると、誰がどこでミスったかをHTMLレポートにまとめます。

## 判定内容
- **最初に死んだ人**（全滅原因の第一候補）をプルごとに特定
- **死亡**：死因の技と、直前10秒の被弾（最大3件、オーバーキル量つき）
- **被ダメージ上昇 / ダメージ低下** デバフ：付いた人と、直前1秒に受けた技（原因候補）
- 全滅確定後5秒以内の死亡は「全滅時」として別に数える
- 同じ攻撃で2秒以内に2人以上死んだら「巻き込み死」として別に数える（最初に死んだ人には数えない）
- 巻き込み死・最初の死亡の瞬間の**立ち位置図**（ボス・鏡・全員の位置と直前3秒の移動）
- 鏡の扇（鏡→対象者の方向に出る）の**誘導者の可能性**がある人を推定
- 人別まとめ・ギミック別（フェーズ｜技 → 誰が何回）・プル別の詳細

## Web版（ブラウザだけで使う）
https://alutye.github.io/fru-p4-sim/miss-analyzer/ を開いてURLを貼り「解析」。
初回だけ FF Logs へのログインを求められます（各自の FF Logs アカウント。APIキーは不要）。
解析結果のページURL（`?url=...` 付き）をそのまま共有できます（開いた人も各自ログインが必要）。

### 設置する人向け（最初の1回だけ）
1. https://www.fflogs.com/api/clients →「Create Client」
   - Name：自由（例：FRU ミス解析）
   - Redirect URL：`https://alutye.github.io/fru-p4-sim/miss-analyzer/`
   - **Public Client にチェックを入れる**（シークレット不要の方式）
2. 表示された Client ID を `config.js` の `FFLOGS_CLIENT_ID` に書いてコミット
   （Public Client の ID は公開されて問題ない値です）
3. GitHub Pages（main ブランチ）で公開

## Python版の使い方
1. Python 3 を入れておく（追加ライブラリは不要）
2. `run.bat` をダブルクリック → URLを貼って Enter
   - `?fight=12` 付きならそのプルだけ、`fight=last` なら最後のプル、なしなら全プル
3. 初回だけ FF Logs API の Client ID / Secret を聞かれる
   - https://ja.fflogs.com/api/clients →「Create Client」
   - Redirect URL は `http://localhost`、Public Client はチェックしない
   - `fflogs_config.json` に保存される（**GitHubには上げないこと**）
4. `reports/` にHTMLが保存されてブラウザで開く

## 調整
`fflogs_config.json` の `"ignore_debuffs"` に名前を入れると、そのデバフは数えません
（処理上わざと付くものが混ざるとき用）。

## 注意
- 非公開ログは読めません（公開／限定公開にする）
- 機械的な判定なので、巻き込まれ死なども含まれます。最終判断はプル別詳細で。
