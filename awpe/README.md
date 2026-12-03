# America Watch Publishing Engine

## 判定

| 対象 | 判定 | 根拠 |
| --- | --- | --- |
| 既存のBuffer接続 | GO | 読み取り専用ジョブが認証、組織、Xチャンネルを確認 |
| 開発ブランチのレビュー | GO | 模擬テスト18件と実Bufferの読み取り専用テストが成功 |
| 本番切替 | HOLD | PRレビュー、旧定期タスクの停止、Pages再ビルドの実環境確認が必要 |
| テスト中の本番投稿 | NO-GO | 開発ブランチのジョブは読み取り専用。本番ジョブはmain限定かつ既定で停止 |

## Pass 1　調査

- 基準コミットは `64250bf821b1cc77f99368d15080afe02f4e10ca`。トップページ、アーカイブ、記事索引110件、独立記事HTML4件、公開検証ワークフロー、Buffer読み取り専用ワークフローを確認。Pagesは `main` のルートからビルドされる既存設定。
- Buffer接続テストは成功。組織と `@watch_americaJP` の照合済み。[GitHub Actions実行結果](https://github.com/kajifukutani/America-Watch/actions/runs/47216917016)
- Buffer GraphQL APIのFreeプランは30日あたり1チャンネルにつき1,000リクエスト、合計最大3,000。APIキーとMCP接続は枠を共有し、短い時間帯の制限も適用される。AWPEは1,000を設計上限とする。 [Buffer料金枠と認証キーの共有](https://support.buffer.com/en-us/articles/using-buffers-api-GtIYIQilz5) · [APIレート制限](https://developers.buffer.com/guides/api-limits.html)
- GitHubの標準トークンで記事をpushした場合、ブランチ公開のPagesビルドは自動起動しない。既存のPages設定を維持しつつ、`pages: write` を持つAWPEジョブからビルドを明示的に要求する。 [Pagesの公開元](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site) · [ビルド要求API](https://docs.github.com/en/rest/pages/pages#request-a-github-pages-build)

## Pass 2　設計

1. 編集者が記事・出典を調べ、専用の `awpe/queue` ブランチに提出する。定期実行はUTCの毎時13分と43分。GitHubが遅延または省略した実行は次回に回る。
2. AWPEが出典確認記録とHTMLのリンク、日付、記事ID、OGP、Twitter Cardを検証する。既存索引のパスと見出し、過去のパス履歴、台帳上の話題IDを照合する。
3. `data/awpe` に記事のハッシュを記録した後、最大2記事のHTMLと索引を同一コミットで `main` へ反映する。非fast-forwardなら次回に最新の `main` から処理する。公開URLから `articles.json` と記事を取得し、ローカルとバイト比較する。必要に応じてPagesのビルドを要求する。
4. 公開を確認した記事に限り、Buffer検索と共有枠の確認後、`automatic` / `shareNow` で送信する。台帳に送信予定を確定してからリクエストする。Bufferの応答が不明なら次回に履歴を検索し、未発見の場合は再送せず保留する。 [Buffer投稿仕様](https://developers.buffer.com/guides/posts-and-scheduling.html)
5. 429の場合は `Retry-After` を適用し、401/403は6時間後に再試行する。確実な拒否でも記事の修正が必要なエラーは保留する。送信済みID、処理時刻、状態、正規化したエラーを台帳に記録する。キー、認証ヘッダー、APIの生レスポンスは保存しない。

## Pass 3　実装と運用

### 記事の入稿

`awpe/queue` の `queue/<YYYY-MM-DD-slug>/` に `article.json` と `article.html` を同じコミットで置く。GitHub上のブランチは公開されるため、入稿には公開可能な原稿だけを置く。日付は日本時間。話題ごとに同じ `story_id` を使い、同じパスは再利用しない。

```json
{
  "date": "2026-12-05",
  "category": "経済・金融・生活",
  "path": "news/2026-12-05-example.html",
  "title": "見出し",
  "summary": "記事の要約",
  "story_id": "example-official-release-2026-12",
  "verified_at": "2026-12-05T09:00:00+09:00",
  "verified_sources": ["https://example.org/official-release"]
}
```

HTMLには実際に確認したHTTPS出典をリンクとして掲載する。現行の記事HTMLと同じ構造を使い、canonical、OGPのURL・見出し・説明・サイト名、Twitter Cardの種別・見出し・説明・ハンドルを揃える。出典の記述と報道内容を突き合わせる工程は入稿者が担当する。AWPEは確認記録とHTMLの対応を検査する。入稿後に修正が必要になった場合、台帳の `staged` 以降は運用担当者が処理状態を照合する。

### 台帳・API枠・復旧

- `data/awpe:ledger.json` とActionsの実行サマリーを確認する。台帳ブランチの削除や強制pushを避ける。各送信試行を数え、各実行2記事、日本時間1日12試行までに制限する。実際のX掲載時刻はBufferとXの処理に依存する。
- AWPEはローリング30日で800リクエストを事前記録する。共有レート制限は応答ヘッダーから読み、30日枠の残り50件を使わない。共有枠は他連携が並行して消費するため、実際の制限はBufferが適用する。対象記事のない実行ではBufferを呼ばない。
- `accepted` はBuffer受付済み、`sent` はBuffer送信済み。 `unknown` では最長約48時間を目安に履歴を照合する。不一致、履歴の取得範囲不足、投稿エラーは保留を続ける。担当者はBufferとXを確認したうえで対応する。送信済み記事を再入稿しない。
- 有効期限は設定値から日本時間で監視し、30日前からActionsに警告し、期限日から処理を停止する。更新時はGitHub Secretと `awpe/config.json` の期限を更新し、読み取り専用テストを実行する。
- 他サイトへの導入時は公開URL、サイト名、Xハンドル、Bufferの対象、キュー・台帳参照と記事索引の互換性を確認する。Python標準ライブラリと公開リポジトリ上の標準GitHub-hosted runnerを使用する。 [GitHub Actionsの課金](https://docs.github.com/en/billing/concepts/product-billing/github-actions)

## Pass 4　検証と切替条件

```sh
python3 -m unittest discover -s awpe -p 'test_*.py' -v
```

テストでは、ローカルのGitリモートと模擬Bufferを使用する。原子的な公開、公開遅延、既存記事の除外、出典・カード検証、送信途中の停止、429再試行、不明結果の履歴照合、上限、期限を検証する。開発ブランチの読み取り専用ジョブが実Bufferの対象、投稿履歴クエリ、利用枠ヘッダーを検証する。

- 公開中の `articles.json` と独立記事HTML4件が基準コミットの内容と一致した。
- 初回の開発ジョブでは、Bufferのポリシー名が公式例と異なり、30日枠の判定に失敗した。ポリシーの定義に含まれる秒数（2,592,000秒）で判定するよう修正し、模擬テスト18件と、実APIの認証・対象・履歴・30日枠の検証が成功した。本番処理ジョブはスキップされた。 [GitHub Actions実行結果](https://github.com/kajifukutani/America-Watch/actions/runs/47219199034)

本番切替はレビュー後に行う。 `awpe/config.json` の `production_enabled` と `legacy_publish_disabled` は切替前に両方 `false` とする。 `main` 上でのみ `initialize` を一度実行して台帳を作成する。手動モード `check-pages` を `main` で実行し、Pagesの明示ビルドが完了することを確認する。このモードは記事の反映とBuffer投稿を行わない。旧定期タスクの投稿ルートを停止し、Bufferに残る旧予約を確認する。そのうえで両設定を `true` にするPRをマージし、新規の確認済み記事1件で初回配信を確認する。停止時は `production_enabled` を `false` に戻す。リポジトリ変数を操作できる管理者は `AWPE_ENABLED=false` でも停止できる。停止前にBufferが受理した投稿はBufferで確認する。
