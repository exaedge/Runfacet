# Codexの使用量データソースとテレメトリー

[English](USAGE_SOURCES.md)

Runfacetは公式Hookを使って新しいCodexの使用量を記録し、任意でOpenTelemetryメタデータによる補足ができます。Session logsの読込は非公式の形式に依存し、Codexの更新で動作しなくなる場合があります。取得したデータは自己責任で使用してください。

<a name="launch-with-the-official-hook-capture"></a>

## 公式Hookによる収集で起動する

Webの既定はCodex Hookです。`~/.runfacet-hook/hook.sqlite3` または `AGENT_USAGE_HOOK_SPOOL` で指定したパスに記録ができるまで待ちます。`AGENT_USAGE_SOURCE` の明示指定で既定値を上書きできます。`AGENT_USAGE_DB` には元のデータベースパスを指定してください。例えば、空いているポートで独立したループバックのWebインスタンスを以下の設定で起動します。

```sh
AGENT_USAGE_SOURCE=codex-hook \
AGENT_USAGE_HOOK_SPOOL="/absolute/private/capture/hook.sqlite3" \
AGENT_USAGE_DB="/absolute/private/usage.sqlite3" \
AGENT_USAGE_PORT=8875 agent-usage-insights
```

標準入力に公式のJSONを渡すローカルの `PostModelRequest` の送信元で以下の収集コマンドを使います。送信元の設定では絶対パスを指定し、記録先の親ディレクトリをあらかじめ `0700` の権限で作成してください。CLIは最初の有効イベントで権限 `0600` のデータベースを作成し、`--spool` 使用時は標準出力に何も出しません。

```sh
/absolute/venv/bin/python -m agent_usage_insights.usage_source_preview record-hook \
  --spool "/absolute/private/capture/hook.sqlite3"
```

このMacの各プロジェクトで記録するため、コマンドは `$CODEX_HOME/hooks.json` に一度だけ登録します。既定のパスは `~/.codex/hooks.json` です。ChatGPTデスクトップアプリのCodexのSettings → HooksまたはCLIの `/hooks` でユーザー単位の定義を確認して信頼を承認します。同じイベントでユーザーHookとプロジェクトHookが二重に動作しないようRunfacetの登録は1つにしてください。Codexが新しいリクエストを送信すると収集が始まります。

記録ファイルには正規化した試行メタデータとカウンターを保持します。新規書き込み時に72時間より古いレコードを除外します。読み取りは直近72時間、50,000試行を上限とします。同一カウンターの再送はその期間内で元の受信時刻を保持します。矛盾する再送は記録を変更せずに失敗します。アーカイブ・バックアップはそれぞれ個別の保持期間に従います。

Webは `usage.codex-hook-<capture-key>.recent-72h.sqlite3` に書き込み、独立した料金用に `usage.codex-hook-<capture-key>.pricing-profile.json` を使用します。別の記録先パスに切り替えると別ストアが作成されます。更新時はHook記録と、利用可能なOpenTelemetryメタデータおよび別のCodexタイトル索引の情報を読み取ります。Codex側のエクスポート設定がある場合、Webは `/v1/logs` で推論強度向けのローカルOTLP JSONを受け入れます。受信を無効にする場合は `AGENT_USAGE_CODEX_OTEL_INGEST=0` を設定します。更新失敗時はHTTP 503を返し、以前にコミットされたスナップショットは読み取り可能なままです。`AGENT_USAGE_SOURCE=session-jsonl` で再起動すると元のデータベースと料金設定に戻ります。

分離されたNative Fullビルドでは、隣接する `read-only-config.json` の `database` をHookの派生スナップショットDB、`pricing_profile` を独立したHook用プロファイルに設定します。Webは最初に同梱単価で計算します。Native用の対応ファイルを用意するには、`GET /api/v1/pricing-profile` の返す `profile` オブジェクトを権限 `0600` でHookプロファイルのパスへ保存するか、Webからそのプロファイルを保存します。元に戻すにはNativeの設定を元のDBとプロファイルの組に戻します。

スナップショットAPIは母集団のカバレッジを不明として報告します。Native Activityでは使用量を観測できなかったマスを不明として扱います。プロジェクトの内訳にはディレクトリのベース名を使います。Hookの会話は独立した行で表示されます。Session logsを明示選択すると、サブエージェントの親リンクとサイドチャットのラベルを取得できる場合があります。

<a name="switch-between-configured-sources-in-settings"></a>

## 設定済みのソースをSettingsで切り替える

ローカルWebダッシュボードでは `AGENT_USAGE_SELECTABLE_SOURCES=1` を設定してソース選択を有効化します。起動時の設定は既定値を指定し、Settings → Data sourceは現在のページのソースを切り替えます。更新、診断、料金は選択されたソースに従います。ページの再読込では設定済みの既定ソースに戻ります。バックグラウンド収集間隔を設定している場合は起動時のソースだけが定期的に公開されます。別ソースは選択または明示的な更新時に読み取られます。

Native FullのRead Onlyモードでは、使用中のread-only設定の隣に非公開の `read-only-alternate-config.json` を配置します。他のソースのスナップショットと料金パスを同じ設定形式で記載します。両方の投影に保存済みデータが必要です。Settingsは別ソースが読み取れることを確認してから切り替えます。Compactと収集側は起動時の設定を使い続けます。再起動すると元のFull設定に戻ります。

既定ソースしか設定されていない場合はSettingsにそれだけを表示します。この操作でHookを追加登録したり収集を開始したりはしません。

<a name="compare-closed-fixture-inputs-in-the-terminal"></a>

## ターミナルで確定済みの合成データを比較する

Session logsと `PostModelRequest` のアダプターで同じ期間の集計結果を比較します。プレビューはRunfacetのスナップショットと同梱料金の計算を使用し、一時データベースと明示的に選択された合成入力を使います。

```sh
sessions_dir=$(mktemp -d)
cp tests/fixtures/usage-source-preview/session.ndjson "$sessions_dir/preview.jsonl"
python -m agent_usage_insights.usage_source_preview preview \
  --source session-jsonl --input "$sessions_dir" \
  --start 2026-11-30T12:00:00Z --end 2026-11-30T13:00:00Z

python -m agent_usage_insights.usage_source_preview preview \
  --source codex-hook --input tests/fixtures/usage-source-preview/hook.ndjson \
  --start 2026-11-30T12:00:00Z --end 2026-11-30T13:00:00Z
```

合成データは両モードとも220トークンとなり、タイムライン、モデル・プロジェクトの内訳、5種類の構成カウンター、キャッシュ比率、単価確認済みの割合、推定費用が一致します。使用量が取得できない再試行はHookのカバレッジに残り、トークンのサンプルは追加されません。同じturn内の2つのモデルリクエストは別々に扱います。1試行の再送は1回だけ集計し、異なる使用量の再送は検証失敗となります。

`record-hook` は標準入力から1件の `PostModelRequest` JSONオブジェクトを受け取り、`--spool` を省略すると1件のNDJSONレコードを標準出力へ書き出します。指定時はローカルのデータベースに記録します。UTCの受信時刻を追加し、端末内のセッション・スレッド・リクエスト識別子をハッシュ化し、プロジェクト比較にディレクトリのベース名を保持して他フィールドを破棄します。収集ファイルは所有者だけがアクセスできるディレクトリに保存します。プレビューには確定した収集ファイルのコピーを渡します。コマンドが受け付ける1イベントの上限は64 KiB、Hook NDJSONのプレビューは16 MiBおよび50,000行を上限とします。CLIはHookの参照先である会話の記録本文を読み取りません。Mac版RunfacetはHookを登録でき、信頼の承認はCodex側で行います。

<a name="what-the-official-data-covers"></a>

## 公式データで確認できる範囲

| Runfacetの機能 | 公式Hookで取得できる情報と制約 |
| --- | --- |
| Overview、Activity、Breakdown | 受信時刻で区切った集計単位、リクエスト単位のモデル、5種類の構成カウンター、報告された合計。プロジェクト名は作業ディレクトリのベース名を使うため、同じ名前のディレクトリがまとめられる場合があります。総トークン数は入力と出力の合計です。 |
| 推定費用とキャッシュ入力比率 | 同じ料金カタログと観測カウンターを使用します。料金不明のものは単価確認済み範囲に含めません。推定費用はサブスクリプションの請求額を表すものではありません。 |
| 会話・タスク分析 | 参照しているHook形式には `thread_id`、`request_id`、`attempt_number`、リクエストの `kind` が含まれます。Conversationsは選択期間と絞り込みの範囲の使用量を短い仮名化スレッドラベルでグループ化します。保持期間内の保存済みHookイベントは次回収集で再投影できます。推論強度、表示名、チャットリンク、親スレッド関係には別のメタデータが必要です。リクエストの種類だけで全体のcompactionや応答のカバレッジは確定できません。 |
| 完全性 | 失敗・キャンセルされた試行に使用量がない場合があります。プロバイダーから不完全と報告された応答にも使用量が含まれる場合があります。Hookを観測していないクライアント・セッションのカバレッジは不明です。収集が停止していた可能性がある場合は、イベントのない区間でも使用量ゼロとは断定できません。 |
| OpenTelemetry | 公式の `turn.token_usage` メトリクスにはトークンの種類とモデル情報がありますが、Runfacetで同じ条件でグループ化するためのスレッドとプロジェクトのキーがありません。Runfacetは許可リストにあるローカルOpenTelemetryイベントを照合できる場合に、Hookの推論強度情報を補足します。使用量の集計にはHookの記録を使います。 |

出典：[Codex 0.172 Hookペイロード](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/hooks/src/events/model_request.rs)、[Codex Hooks](https://learn.chatgpt.com/docs/hooks#premodelrequest-and-postmodelrequest)、[Codex OpenTelemetry](https://learn.chatgpt.com/docs/config-file/config-advanced#observability-and-telemetry)、[Codex App Serverのスレッドメタデータ](https://learn.chatgpt.com/docs/app-server)。

## 保存先と期限処理

Web版は派生データベース `<database stem>.recent-72h.sqlite3`、Mac版の管理下の収集では `recent-72h.sqlite3` を使用します。設定済みの料金プロファイルと元のデータベースは保持します。収集に成功すると、ソースファイルに変更がなくても、保持期限を過ぎたトークンイベント、Healthの呼び出し、compactionをスナップショットの公開時に削除します。ソースの識別や重複集計の防止に必要な一部のメタデータは使用量の保持期限後も残る場合があります。SQLiteの期限処理は論理削除です。
