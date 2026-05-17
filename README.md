# mirakosta-watch (GitHub Actions版)

Hotel MiraCosta (DHM) のキャンセル空きを検出して LINE Messaging API でプッシュ通知する。
GitHub Actions の `schedule` で5分間隔に実行。

## 構成

```
.github/workflows/watch.yml   # スケジュール実行 + state cache管理
mirakosta_watch.py            # 本体
config.json                   # 監視対象URL/ラベル (非秘匿)
requirements.txt
.gitignore
```

- **シークレット**: `LINE_CHANNEL_TOKEN` / `LINE_USER_ID` → GitHub Secrets
- **状態保存**: `state.json` を Actions cache で run間に引き継ぎ
- **コスト**: Publicリポジトリなら標準ランナー無料無制限。Privateだと月8,000分超過で課金されるので **Publicリポジトリ推奨**。

-----

## セットアップ

### 1. リポジトリ作成

GitHubで新規 **Public** リポジトリを作成し、このディレクトリの中身をpush。

```bash
git init
git add .
git commit -m "init"
git branch -M main
git remote add origin git@github.com:YOUR_NAME/mirakosta-watch.git
git push -u origin main
```

### 2. LINE Messaging API の準備

1. <https://developers.line.biz/console/> でプロバイダー&Messaging APIチャネル作成
1. **Channel access token (long-lived)** を発行
1. QRコードでBotを友だち追加
1. **Your user ID** をコピー (`U`から始まる33文字)

### 3. GitHub Secrets 登録

リポジトリ → Settings → Secrets and variables → Actions → **New repository secret**

|Name                |Value          |
|--------------------|---------------|
|`LINE_CHANNEL_TOKEN`|チャネルアクセストークン   |
|`LINE_USER_ID`      |自分のLINE User ID|

### 4. ワークフロー有効化

Actions タブを開いて **I understand my workflows, go ahead and enable them** をクリック。

### 5. 動作確認

Actions タブ → **MiraCosta Watch** → **Run workflow** をクリックし、

- `test_line: true` → LINEに「✅ テスト通知」が届く
- `debug: true` → HTMLスナップショットを `debug-snapshot-*` artifact として保存

artifact をDLしてHTML中身を確認し、`AVAILABLE_KEYWORDS` / `UNAVAILABLE_KEYWORDS` が想定通り含まれるか確認する。

### 6. 監視対象を変える

`config.json` の `target_url` と `label` を編集してpush。日付や人数を変えたければURLパラメータの `useDate=20260917` / `adultNum=2` / `stayingDays=1` を書き換える。

-----

## 動作仕様

|状態遷移                       |LINE通知       |
|---------------------------|-------------|
|INIT → UNAVAILABLE         |❌            |
|INIT → AVAILABLE           |✅            |
|UNAVAILABLE → **AVAILABLE**|✅ ← **本命**   |
|AVAILABLE → AVAILABLE      |❌(連投防止)      |
|any → UNKNOWN              |❌(誤検出回避、ログのみ)|

連投したい場合は `config.json` の `notify_on_unchanged_available` を `true` に。

-----

## GitHub Actions の注意点

### スケジュール精度

`cron: '*/5 * * * *'` と指定しても、GitHub Actions の schedule trigger は**ピーク時に15〜30分遅延**することがある。リアルタイム性が必要ならインターバルを短くしても効果薄。
公平性のため最近は `*/5` 指定でも実質10〜15分間隔になるケースがある。

### state.json の永続化(Actions cache 戦略)

- 毎runで一意キー `mirakosta-state-${run_id}` で保存
- 次回run開始時に `restore-keys: mirakosta-state-` で**最新の prefix一致 cache** を引っ張る
- `cleanup-old-caches` ジョブで最新1件以外の cache を削除して **10GB枠を圧迫しないように**
- 7日間アクセスがないとGitHubが自動削除するが、5分おき実行なら問題なし

### ストレージ使用量

- state.json: 数百バイト
- pip cache: 数十MB
- debug artifact(任意): 数百KB × retention 3日
- **無料枠 500MB(Packagesと共有) に対して圧倒的に余裕**

### 障害時の挙動

- LINE API失敗時: ログにエラー、stateは更新せず次回再試行
- ページ取得失敗時: ログにエラー、stateも更新せず
- UNKNOWN連発時: workflow_dispatch で `debug: true` 実行 → artifact のHTMLを確認しキーワードを調整

-----

## ローカル動作確認(任意)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# 環境変数 or config.json にトークンを設定して実行
export LINE_CHANNEL_TOKEN=xxx
export LINE_USER_ID=Uxxx
python3 mirakosta_watch.py --test-line
python3 mirakosta_watch.py --debug
```

-----

## トラブルシュート

### `status=UNKNOWN` が連発する

Disney側のページがJS必須で `requests` では空室情報が取れていない可能性。`fetch_page` を Playwright 版に差し替える:

```bash
# requirements.txt に追加
playwright>=1.40.0
```

```yaml
# workflowに追加
- run: python -m playwright install --with-deps chromium
```

```python
def fetch_page(cfg, logger):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        ctx = browser.new_context(user_agent=cfg.user_agent, locale="ja-JP")
        page = ctx.new_page()
        page.goto(cfg.target_url, wait_until="networkidle",
                  timeout=cfg.timeout_sec * 1000)
        html = page.content()
        browser.close()
        return html
```

### LINE通知が来ない

1. workflow_dispatch で `test_line: true` を実行してLINE側の問題か切り分け
1. Channel access token は **long-lived** か確認(short-livedは数時間で失効)
1. Botを友だち追加しているか確認(していないと push 失敗)

### cron が動かない

- Publicリポジトリで60日活動がないとscheduledワークフローが自動無効化される。リポジトリにcommitするか手動 Run workflow で活性化される
- リポジトリのデフォルトブランチに `.github/workflows/watch.yml` がないと有効化されない