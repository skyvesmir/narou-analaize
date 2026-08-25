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
- lastup の日次件数: 直近で約2,600〜3,400件/日、古い日付は200〜300件/日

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
