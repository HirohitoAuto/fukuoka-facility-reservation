# fukuoka-facility-reservation
福岡市の体育館の予約空き枠を通知するシステム

## 概要
[福岡市の公共施設予約システム](https://www3.11489.jp/fukuoka/user/AvailabilityCheckApplySelectDays)から、以下の条件の予約空き枠をウェブスクレイピングにて探し、LINE通知をおこなう。

## システム構成
```mermaid
flowchart LR
    cron["cron-job.org<br>Cronjobs: trigger_fukuoka-facility-reservation"]
    subgraph GH["GitHub"]
        actions["GitHub Actions<br>notify.yml"]
        repo[("リポジトリ<br>app/sent_slots.json")]
    end
    app["app/run.py<br>Scraper / SentSlotsStore / LineMessenger"]
    site["福岡市 公共施設予約システム"]
    line["LINE Messaging API<br>公式アカウント: Sneak Dog"]
    group["LINEグループ<br>ガッと体育館予約"]

    cron -->|"①workflow_dispatch<br>GitHub API を10分に1回呼び出し"| actions
    actions -->|"②実行"| app
    app -->|"③スクレイピングで空き枠取得"| site
    app <-->|"④通知済み枠の読み書き"| repo
    app -->|"⑤Flex Message 送信"| line
    line -->|"⑥通知"| group
    actions -->|"⑦sent_slots.json の更新をコミット"| repo
```

### 処理フロー
1. cron-job.org が10分に1回 GitHub API を呼び、`notify.yml` を `workflow_dispatch` で起動する
2. GitHub Actions が `app/run.py` を実行する
3. [福岡市の公共施設予約システム](https://www3.11489.jp/fukuoka/user/AvailabilityCheckApplySelectDays)をスクレイピングし、検索条件に合致する空き枠を探索する。ページ内の「次の期間」を押下し、可能な限り長い期間を調査する。カレンダーで空きのある日は時間帯別空き状況を開き、利用時間を含む枠を探す
4. `sent_slots.json` を参照して通知済みの枠を除外する
5. 新規の空き枠を1通の Flex Message にまとめ、LINE Messaging API（Sneak Dog）で送信する
6. 通知先のグループ「ガッと体育館予約」に届く
7. GitHub Actions が `sent_slots.json` の更新をリポジトリにコミットする

## コード
Python 3.12 以上・`uv` で管理する。`app/run.py` が全体の流れを担い、役割ごとにモジュールを分けている。

- `app/run.py`: 環境変数を検証し、`Scraper` で空き枠を取得する。`SentSlotsStore` で通知済みを除外し、新規の空き枠を1通にまとめて `LineMessenger` で送信する。スクレイピングや LINE 送信に失敗した場合は終了コード1で終了する
- `app/src/config.py`: 検索条件 `SearchCondition`（施設分類・施設名・室場・時間帯・利用時間・曜日・探索期間の上限・再通知間隔）を定義し、実際の値を `SEARCH_CONDITION` に持つ
- `app/src/scraper.py`: `Scraper` が予約システムの画面遷移を再現して空き枠 `Slot` を返す。通信は `tenacity` による指数バックオフで最大5回リトライする
- `app/src/utils/line_messenger.py`: LINE Messaging API で Flex Message（空き枠一覧と予約システムを開くボタン）をグループに送信する
- `app/src/utils/sent_slots_store.py`: 通知済みの空き枠を `app/sent_slots.json` に読み書きする

## 検索条件

| 項目 | 条件 | 備考 |
| --- | --- | --- |
| 表示期間 | 1か月 | デフォルトでは日付欄には実行日が入力されている |
| 表示形式 | カレンダー | 各施設のカレンダーが表示されるが、「競技場」のみが検索対象<br>「次の期間」ボタンを押下すると、次の1カ月のカレンダーが表示される |
| 表示時間帯 | 夜間 |  |
| 表示曜日 | 火曜日、水曜日、木曜日、金曜日 |  |
| 利用時間 | 20:00〜22:00 を含む枠 | 時間帯別空き状況で確認する。競技場の各面（１／２Ａ面、１／５Ｄ面など）が対象 |

## 実装メモ
- 予約システムは画面遷移の状態をサーバ側セッションで保持するため、画面と同じ順に API を呼び出す
  1. Home で施設分類「スポーツ施設（体育館）」を選択
  2. 施設選択で `target_facilities` に指定した体育館（現在は南体育館のみ）を選択
  3. 施設別空き状況で 1か月・カレンダー・夜間 を指定して検索する
  4. カレンダーで「空き」「一部空き」の日を選択して時間帯別空き状況を開き、予約可能かつ利用時間を含む枠を抽出する。一度に選択できるのは最大10件のため、10件ずつ繰り返す
  5. 「前に戻る」で施設別空き状況に戻り、「次の期間」で次の1か月に進む
- カレンダー表示では曜日の絞り込みが無効になるため、曜日はアプリ側で絞り込む
- 予約受付期間外（抽選・申込期間外のみ）の月に達したら探索を終了する。「次の期間」の押下は最大 `max_periods`（既定24回）までで、上限に達した場合は警告ログを出して終了する
- 通知済みの空き枠は `app/sent_slots.json` に通知時刻（unix_timestamp）とともに記録し、`renotify_after`（既定24時間）以内の重複通知を防ぐ。それ以上経った枠がまだ空いていれば再通知する。埋まった枠が再び空いた場合も再通知する

## ディレクトリ構成
```
.
├── .github/
│   └── workflows/
│       └── notify.yml            # 外部からの workflow_dispatch で実行し、通知記録をコミット
├── app/
│   ├── run.py                    # エントリーポイント（空き枠の抽出と LINE 通知）
│   ├── sent_slots.json           # 通知済み空き枠の記録
│   └── src/
│       ├── config.py             # 検索条件（SEARCH_CONDITION）
│       ├── scraper.py            # 予約システムのスクレイピング
│       └── utils/
│           ├── line_messenger.py     # LINE Messaging API での送信
│           └── sent_slots_store.py   # 通知済み空き枠の読み書き
├── pyproject.toml                # 依存パッケージ
└── uv.lock
```

## 検索条件の変更
`app/src/config.py` の `SEARCH_CONDITION` を編集する。

```python
SEARCH_CONDITION = SearchCondition(
    facility_category=FacilityCategory.GYM,   # 施設分類
    target_facilities=frozenset({"南体育館"}),  # 対象の施設名（完全一致）
    target_room="競技場",                      # 室場名
    time_zone=TimeZone.NIGHT,                 # 表示時間帯
    time_from=time(20, 0),                    # 利用時間（この時間を含む枠が対象）
    time_to=time(22, 0),
    weekdays=frozenset({Weekday.TUESDAY, Weekday.WEDNESDAY, Weekday.THURSDAY, Weekday.FRIDAY}),
    max_periods=24,                           # 「次の期間」を押下する最大回数（省略時は24回）
    renotify_after=timedelta(hours=24),       # 通知済みの枠がまだ空いている場合に再通知するまでの時間（省略時は24時間）
)
```

表示期間（1か月）と表示形式（カレンダー）は解析処理の前提のため固定とし、`scraper.py` で管理する。

## 実行方法
`.env` に以下を設定して実行する。GitHub Actions では同名の Secrets を設定する。

| 環境変数 | 内容 |
| --- | --- |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE Messaging API のチャネルアクセストークン |
| `LINE_GROUP_ID` | 通知先の LINE グループ ID |

```bash
uv sync
uv run python app/run.py
```

GitHub Actions（`.github/workflows/notify.yml`）は `workflow_dispatch` のみで起動する。外部サービスから GitHub API（`POST /repos/{owner}/{repo}/actions/workflows/notify.yml/dispatches`、`{"ref":"main"}`）を定期的に呼んで実行し、`app/sent_slots.json` の更新をコミットする。

## 今後の機能追加メモ
- 他プロジェクトのLINE情報を使用しているので、本プロジェクト用に作成
