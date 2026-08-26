# narou-analaize プロジェクトメモ

「小説家になろう」アクセス解析ツールの開発リポジトリ。

## 使い方（実装済み）
```bash
pip install fastapi "uvicorn[standard]" requests jinja2 python-multipart
uvicorn narou_analaize.server:app --port 8310   # → http://127.0.0.1:8310
```
- DBは `~/.narou-analaize/data.db`（環境変数 `NAROU_ANALAIZE_DB` で変更可）
- テスト: `python3 -m pytest tests/ -q`（フィクスチャベース、ネットワーク不要）

## アーキテクチャ（v0.1 実装済み）
- `narou_analaize/narou_api.py`: 公式APIクライアント（小説API・ランキングAPI、429リトライ付き）
- `narou_analaize/kasasagi.py`: KASASAGIスクレイパー（2秒間隔レート制限、UA識別付き）
- `narou_analaize/db.py`: SQLite蓄積層（novels/registry/episode_snapshots/daily_access/hourly_stats/update_events）
- `narou_analaize/collector.py`: 収集パイプライン（1作品失敗でも続行、更新イベント自動検知）
- `narou_analaize/analytics.py`: 更新反応分析／離脱カーブ／ファン化率／投稿時間推奨
- `narou_analaize/server.py`: FastAPIダッシュボード（/, /register, /novel/{ncode}, /collect, /api/novel/{ncode}）
- `web/templates/`: Jinja2テンプレート＋Chart.js

## 既知の設計上の注意
- KASASAGIのエピソード別PVは「その日に読まれた回数」（累積ではない）。離脱カーブの精度は日次収集の蓄積量に依存
- 更新反応分析は collector が general_lastup 変化を検知して初めて update_events に乗る（2回目の収集から有効）
- 投稿時間推奨は hourly_stats の蓄積が必要（現状はtopページ時間別の保存ルーチン未実装＝Phase 4候補）

## 全件取得（実装・検証済み: full_fetch.py）
- 公式制約: lim最大500 / st（開始位置）最大2000 → 素直なページングでは1条件2000件まで（超過は ERROR）
- 回避策: `lastup=UNIXタイムスタンプ範囲` で検索窓を絞り、バケットが2000件以下になるまで再帰的に半分割
- 実測値（2026-08-25）: 全作品数 1,239,903件。直近1日分(lastup指定)を **8,188件・重複ゼロ**で取得成功
- 使い方: `python -m narou_analaize.full_fetch 2026-08-20`（引数=起点日。全期間は数時間〜要検討）
- firstup による日付絞り込みは不可（タイムスタンプ形式でも allcount=0。lastupのみ可）

## 章別PVの全件取得（2026-08-25 実証済み）
- **結論: 1日×全話数のエピソード別PVを完全取得できる**
- ページング: `?date=YYYY-MM-DD&sort=1&pv=N`（N=ページ番号、1ページ500話、上限なし）
  - sort=1=エピソード昇順（必須。無指定/sort=0は降順）
- **重大な罠（実測）**: pv=N 応答では「Nページ目の担当範囲のみ実値」で他行は0埋めダミー。
  さらにユニークテーブルは常に1ページ目(ep1〜500)のみ実値。
  → fetch_chapter() はフィールド単位マージ: PV>0の行だけを各ページから採用し、
  UQは1ページ目分のみ信頼。真の0は「行なし」として記録される（集計時に0扱い）
- 実証1: 本好き(n4830bu)677話 → 677話・欠落ゼロ
- 実証2: 超長編(n5128ej)**32,425話** → 65ページループで**32,425話・欠落ゼロ**
- 遡行範囲: 過去日付も取得可（2014-07-03以降＝KASASAGI集計開始日。それ以前はPV全0）
- 日別(day)ページ: 月単位で2014年8月まで遡行可
- 注意: JS埋め込みチャートデータ(chart_data_allpv/uni)は上位3000話で打ち切り。
  liリスト側（正規表現パース対象）は全行返るので問題なし
- コスト: 32425話×1日 ≒ 65リクエスト。毎日全話×全期間の遡行パック取得は要レート配慮
- **整合性検証（本好き8/24）**: 章別合計199,345 + 作品トップ44,590 ≒ 日別合計243,754。
  章別PV＝エピソード本文ページへのアクセスの完全データ（乖離はトップ等の非エピソード分＝仕様）

## 遡行収集と累積離脱カーブ（2026-08-25 実装済み）
- `collector.backfill(conn, ncode, days)`: 過去N日分の章別PVを遡行取得して episode_snapshots に蓄積
  - 当日(今日)は集計中のため除外（until=昨日デフォルト）
  - 全滅時は早期打ち切り、部分的な空日はスキップして継続
- `analytics.analyze_dropoff()` 改修: 蓄積された全アクセス日分を合算した累積カーブを返す
  - DropoffCurve に mode("cumulative"/"daily") と days_aggregated を追加
  - 基準値は ep1、PV全ゼロならユニーク合算にフォールバック
- UI: 作品ページに「遡行取得」ボタン（7/30/90/365日選択）→ POST /novel/{ncode}/backfill
  - カーブは折れ線チャート化。単日モード時は精度向上の案内を表示
- 解釈上の注意: 累積カーブはバックログ読みの影響で最新話側が高くなる（入口≠ep1のみ）。
  序盤エピソードの落ち幅（新規読者の離脱ポイント特定）に使うのが有効

## 下調べ結果（2026-08-25時点、実API検証済み）

### データソース
1. **なろう小説API** `https://api.syosetu.com/novelapi/api/`
   - 作品メタデータ全部（タイトル/ジャンル/キーワード/文字数/掲載話数/初回・最終掲載日等）
   - ポイント系: global_point, daily/weekly/monthly/quarterly/yearly_point
   - 反応系: fav_novel_cnt(ブックマーク), impression_cnt(感想), review_cnt(レビュー)
   - `opt=weekly` で weekly_unique（週間ユニークユーザー、火曜早朝更新）
   - out=json&of=t-n-gp... で項目絞り。lim最大500/st最大2000でページング。全作品数約124万件
   - 認証不要・R18は対象外・反映遅延5分〜最大2時間・キャッシュ2週間以内更新推奨（公式注意事項）
2. **ランキングAPI** `https://api.syosetu.com/rank/rankget/`（※rankapi/ではなくrankget/が正）
   - `rtype=YYYYMMDD-d|w|m|q`。日間=毎日4-7時に作成されたスナップショットのみ、週間=火曜日のみ、月間/四半期=1日のみ。順位1-300＋pt。
   - 2013-05-01以降の履歴あり。動作確認済み（20250822-d 等）
3. **KASASAGI（アクセス解析）** `https://kasasagi.hinaproject.com/access/{top|chapter|day|month}/ncode/{ncode}/`
   - **ログイン不要で他者作品も閲覧可能**（n2267be=Re:ゼロで実検証済み）
   - top: 本日/昨日の時間別PV（合計/APP/SP/PC）
   - chapter: 日付指定でエピソード別PV・ユニーク（並び替え可）、目次ページ分は含まれない
   - day: 月ごとの日別PV（PC/SP/APP内訳）。dayページに過去全月へのリンクあり
   - month: 年ごとの月別PV＋前年比
   - ユニークアクセスは2日遅れ反映。公式APIなし＝HTML解析必須。robots.txtは404HTMLを返す（明示的拒否なし）

### PoC検証済み（poc/kasasagi_poc.py）
- chapter ページ: エピソード別PVを500件パース成功（ep番号→PV。デフォルトは直近集計日・エピソード降順500件表示）
- day ページ: `?month=YYYYMM` GET パラメータで任意月の日別PV（合計/APP/SP/PC）取得可能。41行パース成功
- 行のテキスト形式: `08/01(土) 37,365&nbsp;人 400 25,542 11,423`（合計/APP/SP/PC）
- ユニークアクセスも同ページに併記（2日遅れ）。月サマリ（合計・前月比・日別平均）も取得可
- 注意: PVテーブルとユニークテーブルが同形式のため、パース時は「ページビュー」セクションか「ユニークアクセス」セクションかを分離すること

### 既存ツール
- NAROU CHART（narouchart.app）: ランキング可視化サービス
- karupoimou氏: 全作品一括取得スクリプト（約90分/全件）
- 猫山知紀氏(note): KASASAGI部分別データを引っ張る個人用累計集計ツール
- deflis/node-narou（TSラッパー）、narou4py等のPythonラッパー

### 制約・リスク
- KASASAGIは非公式スクレイピングになるため、適切な間隔・UA識別・負荷配慮が必要。公開サービス化する場合は運営(HinaProject)へ確認が望ましい
- 小説APIのst上限2000×lim500で全件取得にはページング設計が必要
- PVの時系列「生値」はKASASAGI側に永続しない前提で、日次バッチでの蓄積設計が基本

## アプリ改良（2026-08-25 実装済み）
### 新分析軸のUI反映
- 作品ページ: サマリー配下に「誕生タイプ（爆発型🔥/地味スタート🌱＋day1→day3倍率）」「GP-PV乖離」「推移判定（一発屋💀/減衰📉/持続型✓）」を表示
- 一覧ページ: 「誕生タイプ」「推移判定」列をバッジ付きで追加。/compare へのリンク付き
- `/compare`: 20作品比較ダッシュボード新設
  - 誕生初速散布図（X=初日PV対数、Y=day3/day1倍率、クリックで作品ページへ遷移）
  - GP×直近日均PV散布図（両対数。「読まれてるのに低GP」をオレンジで強調）
  - 全作品一覧表（成長倍率降順）＋見方ガイド
- `GET /api/novel/{ncode}` に launch/gp_pv_gap/one_hit を追加

### 時間別収集（投稿時間推奨の実用化）
- `kasasagi.fetch_hourly(ncode)` / `parse_hourly(html)`: topページの「本日/昨日」時間別PVをパース
  - セクション区切りは「本日 YYYY/MM/DD(曜) のページビュー」。行形式「0時 6,428 PV APP SP PC」（合計値がtopページ総PVと一致することを実機検証済み）
- `db.save_hourly_stats(conn, ncode, hourly_by_date)`: hourly_stats へ保存（ncode小文字化）
- collector.collect_novel が収集時に自動で時間別も取得（失敗しても収集全体は継続）
- 毎日収集を回すと曜日×時間帯の平均が溜まり、recommend_post_hour が実データで動くようになる

### テスト
- tests/test_parsers.py: 新分析軸3種（launch_profile 通常/爆発型、gp_pv_gap、one_hit）+ parse_hourly/save_hourly_stats のテスト追加。**25 passed**

## 単一HTMLレポート（2026-08-26 実装済み `export_html.py`）
- 使い方: `python -m narou_analaize.export_html [出力パス]`（デフォルト ./narou_report.html）
- サーバー統合: `GET /export` でダウンロード（attachment、narou_report_YYYY-MM-DD.html）。一覧ページにリンクあり
- 構成: build_report_data（全作品のサマリー+各種分析+daily/dropoff/hour_rec）→ render_html（自己完結HTML）
- Chart.js: `_load_chartjs()` はローカルキャッシュ `~/.cache/chartjs/chart.umd.min.js`（環境変数 CHARTJS_CACHE で変更可）を内蔵。
  `</script` を含む配信物は埋め込まずCDNタグへフォールバック。オフラインでも開ける
- エスケープ: タイトル等のテキストは html.escape、ROWS JSON は `</` → `<\/` に置換（XSS対策）
- ブラウザ検証済み: サマリー表/散布図2種/作品別日別PVチャートの描画を確認
- テスト: TestExportHtml 6件追加 → **31 passed**

## 単一HTMLアプリ（2026-08-26 実装済み `export_html.py` + `web/app_template.html`）
- 使い方: `python -m narou_analaize.export_html [出力パス]`（デフォルト ./narou_report.html）
- サーバー統合: `GET /export` でダウンロード（attachment、narou_report_YYYY-MM-DD.html）。一覧ページにリンクあり
- 構成: build_report_data（全作品のサマリー+各種分析+daily/dropoff/hour_rec）→ render_html（SPA風単一HTMLアプリ）
- SPA構造: `web/app_template.html` をベースに `__CHARTJS__` と `__DATA__` を置換
  - サイドバー: 作品一覧＋誕生タイプ/推移判定バッジ
  - 比較ダッシュボード: サマリー表＋散布図2種（クリックで作品詳細へ）
  - 作品詳細: サマリー・新分析軸・日別PV・離脱カーブ・投稿時間推奨
- Chart.js: `_load_chartjs()` はローカルキャッシュ `~/.cache/chartjs/chart.umd.min.js`（環境変数 CHARTJS_CACHE で変更可）を内蔵。
  `</script` を含む配信物は埋め込まずCDNタグへフォールバック。オフラインでも開ける
- エスケープ: DATA JSON は `</` → `<\/` に置換（XSS対策）
- ブラウザ検証済み: サイドバー切替・比較散布図・作品詳細（日別PV/離脱カーブ）の描画を確認
- テスト: TestExportHtml 6件 → **31 passed**
