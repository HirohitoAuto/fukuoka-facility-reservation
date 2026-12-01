# fukuoka-facility-reservation
福岡市の体育館の予約空き枠を通知するシステム

## 概要
[福岡市の公共施設予約システム](https://www3.11489.jp/fukuoka/user/AvailabilityCheckApplySelectDays)から、以下の条件の予約空き枠をウェブスクレイピングにて探し、LINE通知をおこなう。

## 検索条件

| 項目 | 条件 | 備考 |
| --- | --- | --- |
| 表示期間 | 1か月 | デフォルトでは日付欄には実行日が入力されている |
| 表示形式 | カレンダー | 各施設のカレンダーが表示されるが、「競技場」のみが検索対象<br>「次の期間」ボタンを押下すると、次の1カ月のカレンダーが表示される |
| 表示時間帯 | 夜間 |  |
| 表示曜日 | 火曜日、水曜日、木曜日、金曜日 |  |

## 処理フロー
1. [福岡市の公共施設予約システム](https://www3.11489.jp/fukuoka/user/AvailabilityCheckApplySelectDays)をスクレイピングし、検索条件に合致する空き枠を探索。ページ内の「次の期間」を押下し、可能な限り長い期間を調査する。

2. LINEで通知をおこなう

## 実装メモ
- 予約システムは画面遷移の状態をサーバ側セッションで保持するため、画面と同じ順に API を呼び出す
  1. Home で施設分類「スポーツ施設（体育館）」を選択
  2. 施設選択で「個人利用」以外の体育館をすべて選択
  3. 施設別空き状況で 1か月・カレンダー・夜間 を指定して検索し、「次の期間」を繰り返す
- カレンダー表示では曜日の絞り込みが無効になるため、曜日はアプリ側で絞り込む
- 「空き」「一部空き」を通知対象とする。予約受付期間外（抽選・申込期間外のみ）の月に達したら探索を終了する
- 通知済みの空き枠は `app/sent_slots.json` に記録し、同じ枠を重複通知しない。埋まった枠が再び空いた場合は再通知する

## ディレクトリ構成
```
app/
├── run.py                    # エントリーポイント（空き枠の抽出と LINE 通知）
├── sent_slots.json           # 通知済み空き枠の記録
└── src/
    ├── scraper.py            # 予約システムのスクレイピング
    └── utils/
        ├── line_messenger.py # LINE Messaging API での送信
        └── sent_slots_store.py
```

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

GitHub Actions（`.github/workflows/notify.yml`）では毎時0分に実行し、`app/sent_slots.json` の更新をコミットする。
