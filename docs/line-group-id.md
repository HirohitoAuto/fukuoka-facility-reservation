# LINE グループ ID の取得手順

Bot からグループへ通知するには、そのグループの `groupId`（`C` で始まる 33 文字）が必要です。
`groupId` を返す API はなく、Bot が受け取る Webhook イベントにだけ含まれます。
この手順では、使い捨ての受信先 [webhook.site](https://webhook.site) で、そのイベントを受け取ります。

取得した値は、GitHub Actions の Secret `LINE_GROUP_ID` として使います。

## 前提

- LINE Developers コンソールに Messaging API チャネルがある
- チャネルアクセストークンを発行済み
- Bot を友だち追加済み

## 手順

### 1. グループ参加を許可する

LINE Official Account Manager の「設定 → 応答設定」で、「グループ・複数人トークへの参加を許可する」をオンにします。

### 2. 受信用 URL を用意する

1. <https://webhook.site> を開きます。
2. 画面に表示された一意の URL（`https://webhook.site/<uuid>`）を控えます。

### 3. Webhook URL を設定する

1. LINE Developers コンソールで対象チャネルの「Messaging API 設定」を開きます。
2. 「Webhook URL」に手順 2 の URL を設定し、「更新」を押します。
3. 「Webhookの利用」をオンにします。

### 4. Bot をグループに招待し、発言する

1. LINE アプリで Bot をグループに招待します。招待できるのは、Bot を友だち追加した人です。
2. グループで任意のメッセージを送ります。Bot へのメンションは不要です。
   すでに Bot が参加済みのグループでも、発言すればイベントが届きます。

### 5. groupId を読み取る

webhook.site に届いたリクエストの JSON から、`events[0].source.groupId` を控えます。

```json
{
  "destination": "U…",          // Bot 自身の userId
  "events": [
    {
      "type": "message",
      "source": {
        "type": "group",
        "groupId": "C…",        // これが取得したい値
        "userId": "U…"          // 発言した人の userId
      }
    }
  ]
}
```

`source.type` が `group` のイベントだけが対象です。
Bot の参加時には `join` イベントも届き、同じ位置に `groupId` が入っています。

### 6. Webhook を元に戻す

取得できたら、すぐに次のどちらかを行います。

- 「Webhookの利用」をオフにする
- Webhook URL を、本来の受信先に戻す

Bot がグループにいる間、グループの発言はすべて Webhook URL に送られます。
webhook.site は第三者のサービスなので、元に戻すまでの時間を短くしてください。

### 7. Secret に登録する

```sh
gh secret set LINE_GROUP_ID --body "<取得した groupId>"
```

## 注意

- 発言内容が webhook.site を通ります。取得用には、テスト用の新しいグループを使い、テストメッセージだけを送ってください。
- ID は、チャネルごとに異なります。別のチャネルで取得した ID は使えません。
- `groupId` とチャネルアクセストークンは、リポジトリにコミットしないでください。
- Secret は上書きすると、元の値を読み戻せません。

## 関連

- ワークフロー: `.github/workflows/notify.yml`（`LINE_GROUP_ID` を参照）
- 送信処理: `app/src/utils/line_messenger.py`
