# Runfacetのインストールと設定

[RunfacetのREADME](../README.ja.md) · [English](SETUP.md)

Mac版とローカルWeb版では、[Claude Code（プレビュー）](#claude-code)と[Codex](#connect-codex)を切り替えて使用量を確認できます。

## Mac版

<a name="compatibility"></a>

### 動作環境

| 項目 | 対応状況 |
| --- | --- |
| 対象OS | macOS 15以降 |
| 対応Mac | Apple Silicon（arm64） |
| 動作確認済み | macOS 27.2、macOS 27.3 |
| 対象範囲内のその他のmacOSバージョン | 未検証 |
| Intel Mac（x86_64） | 非対応 |

<a name="requirements"></a>

### 必要なもの

- macOS 15以降のApple Silicon搭載Mac。
- Codexを使う場合は、`PostModelRequest` Hookに対応するChatGPTデスクトップアプリのCodex、またはCodex CLI。Runfacetとの接続前にCodexの初期設定とサインインを済ませます。

配布パッケージにはPythonインタープリタとローカルの使用量処理用ヘルパーが含まれます。ソースからビルドする場合は[開発者ガイド](development/README.ja.md#build-from-source)を参照してください。

<a name="install-the-mac-release"></a>

### 配布パッケージからインストールする

1. リポジトリの[Releases](https://github.com/exaedge/Runfacet/releases/latest)を開き、Apple Silicon向けのZIP（`Runfacet-*-macos-arm64.zip`）と、対応する `.sha256` ファイルをダウンロードします。
2. ターミナルでZIPと対応するチェックサムファイルのあるディレクトリを開いて `shasum -a 256 -c Runfacet-*-macos-arm64.zip.sha256` を実行し、結果が `OK` であることを確認します。
3. ZIPをダブルクリックして展開し、Finderで `Runfacet.app` を「アプリケーション」に移動します。
4. 「アプリケーション」からRunfacetを開くとmacOSのメニューバーにアイコンが表示されます。Pythonは同梱済みのため、Python、Xcode、Node.jsを別途インストールする必要はありません。
5. [Claude Code](#claude-code)または[Codexとの接続](#connect-codex)へ進みます。

Mac版の配布パッケージはApple Siliconのネイティブ実行に必要なad hoc署名を使用しています。AppleのDeveloper ID署名・公証は付いていません。macOSで初回起動が拒否された場合、入手元とチェックサムを確認し、[Appleの案内](https://support.apple.com/ja-jp/102445)を参照してください。信頼できるダウンロードであれば、一度起動を試した後、「システム設定」→「プライバシーとセキュリティ」で該当アプリの起動を個別に許可できます。管理対象のMacでは許可できない場合があります。Gatekeeperの全体設定は変更しないでください。

ad hoc署名の配布版は更新後に再承認が必要になる場合があります。利用枠のバックグラウンド収集もmacOSによる新しいアプリの登録の受け入れに依存します。更新後に次の記録が取得できるか確認してください。

<a name="connect-codex"></a>

### Codexと接続する

1. Runfacetのメニューバーアイコンをクリックし、Open Full Viewを選択します。概況（Overview）でConnect Codexを選び、記録先のパスを確認してAdd Runfacet hookを選択します。
2. ChatGPTデスクトップアプリのCodexではSettings → Hooksを開き、Record Runfacet usageを確認して信頼を承認します。Codex CLIでは `/hooks` から同じユーザーHookを確認・承認します。
3. ローカルのCodexチャットでリクエストを1件完了します。概況（Overview）に戻り、30mや3hなどの直近期間を選択します。最初の記録に成功するとFirst usage recordedが表示されます。
4. Runfacetにモデル、時刻、トークン数が記録されていることを確認します。必要に応じてRefreshを選択してください。その後はOpen Full ViewまたはCompactから使用量を確認できます。

Runfacetの管理下のセットアップでは、使用量を `~/Library/Application Support/Runfacet/Managed Codex/hook.sqlite3` に記録します。すでにRunfacetのHookを手動登録している場合は、2つ目を追加する前に既存設定を確認してください。Runfacetの管理下のセットアップでは他のCodex Hookは保持されます。

<a name="usage-limits-and-activity"></a>

<a name="claude-code"></a>

### Claude Code（プレビュー）

Mac版のフルダッシュボードまたはWeb版で「Claude Code」を選びます。CodexのHook登録は不要です。Claude Codeの利用後に更新すると、`~/.claude/projects` 内のセッションログから使用量を集計します。アカウントやワークスペースを特定できない履歴は「所属不明」にまとめます。

ログ形式は非公式で、Claude Codeの更新によって一部の項目が取得できなくなる場合があります。

### 利用枠とアクティビティ

Full Viewでアクティビティ（Activity）を開きます。Codex Usage Limitsには既存のChatGPTサインイン情報と、対応するローカルのCodex CLIが必要です。利用枠のデータを取得できない場合はCodex CLIをインストールまたは更新し、サインインしてRefreshを選択します。

Enable 15-minute historyを選ぶと、現在のmacOSユーザー向けにRunfacetのバックグラウンド処理が登録されます。登録時と以後15分ごとに、サインイン済みのCodex CLIから利用枠情報を取得し、Application Supportフォルダ内の `Runfacet/Codex Usage Limits` に記録します。Runfacetのウィンドウやアプリを閉じていても動作します。macOSが承認を求めた場合は「システム設定」のログイン項目を開き、Runfacetのバックグラウンド記録を許可します。内部のサービス識別子は `ai.exaedge.runfacet.usage-limit-history.v4` で、macOSの画面にはアプリ名や署名の発行元が表示される場合があります。承認しない場合は自動記録が動作しませんが、Codexが利用できる状態であればRunfacetのRefreshから現在の利用枠を確認できます。アクティビティでStop recordingを選ぶと登録が解除され、以降のバックグラウンド記録が停止します。既存の履歴は残ります。

利用枠を取得できなかった期間には欠測が生じる場合があります。週間グラフは同じアカウント・ワークスペース内でプランを変更しても履歴を保持し、変更を最初に検出した時点を示します。バックグラウンド記録はmacOSがアプリの署名識別情報と登録を受け入れることに依存します。

Runfacetは、端末内の使用データの読み込み・集計やCodex Hookの記録時に、同梱のPythonヘルパーを起動します。ビルドによってアクティビティモニタでは `python3.13` または `Runfacet Helper` と表示される場合があります。登録・承認済みのCodex Hookは、Runfacetを終了しても解除されません。新規のHook記録を止めるには「設定」→「データとプライバシー」でDisconnect Codexを選ぶか、手動設定の場合はRunfacetのエントリだけを削除してください。

Compactの既定の更新間隔は1分です。Refreshを右クリックして変更できます。Full Viewには期間、集計間隔、絞り込みなどの操作があります。「設定」→「表示」→「言語」で英語、日本語、ベトナム語、またはシステム言語を選べます。

<a name="web-dashboard"></a>

## Webダッシュボード

<a name="web-requirements"></a>

### 必要なもの

- Python 3.11以降、[uv](https://docs.astral.sh/uv/)。
- Node.js 22.12以降、[pnpm](https://pnpm.io/installation)。pnpmは[package.json](../package.json)で指定されたバージョンを使用してください。
- 記録用Hookに対応するローカルのCodex。任意のデータソースとしてSession logsを選択する場合は端末内のSession logsが必要です。

GitHubのCodeメニューからこのリポジトリをクローンし、チェックアウト先でターミナルを開きます。指定されたPython環境の準備とHook登録を行うには、ダッシュボード起動前に以下の手順を実施します。

<a name="manual-codex-hook-registration"></a>

### Codex Hookを手動登録する

RunfacetはCodexのユーザー単位の `PostModelRequest` Hookを使用します。すでにMac版を接続済みの場合、この手動登録を省略し、Web起動時にMac版の記録先を指定してください。

1. チェックアウト先で記録用プログラムをインストールし、リポジトリ外に非公開の記録先ディレクトリを作成します。

   ```sh
   uv sync --extra dev --frozen
   mkdir -p -m 700 "$HOME/.runfacet-hook"
   ```

2. `~/.codex/hooks.json` を開きます。`CODEX_HOME` を設定している場合は `$CODEX_HOME/hooks.json` を使用します。次の例は空のファイルから設定する場合です。チェックアウト先の `.venv/bin/python` と記録ファイルの実際の絶対パスに置き換えてください。すでにHookが設定されている場合は、新しいグループだけを `PostModelRequest` 配列に追加し、他の定義を保持します。

   ```json
   {
     "hooks": {
       "PostModelRequest": [
         {
           "hooks": [
             {
               "type": "command",
               "command": "'/absolute/path/to/runfacet/.venv/bin/python' -I -m agent_usage_insights.usage_source_preview record-hook --spool '/absolute/path/to/.runfacet-hook/hook.sqlite3'",
               "timeout": 3,
               "statusMessage": "Record Runfacet usage"
             }
           ]
         }
       ]
     }
   }
   ```

3. ChatGPTデスクトップアプリのCodexのSettings → Hooks、またはCodex CLIの `/hooks` でRecord Runfacet usageを確認し、信頼を承認します。
4. ローカルのCodexチャットでリクエストを1件完了します。最初に受理されたイベントで端末内にSQLiteの記録ファイルが作成されます。登録形式と信頼承認については[Codex Hooksの公式ガイド](https://learn.chatgpt.com/docs/hooks)を参照してください。

<a name="start-the-dashboard"></a>

### ダッシュボードを起動する

リポジトリのルートディレクトリで実行します。

```sh
./scripts/run-local.sh
```

このスクリプトはロック済みの依存関係をインストールし、フロントエンドをビルドしてローカルWebサーバーを起動します。既定のポートを使用する場合は [http://127.0.0.1:8765](http://127.0.0.1:8765) を開きます。Runfacetの既定のデータソースはCodex Hookで、記録先は `~/.runfacet-hook/hook.sqlite3` です。Mac版の管理下の記録先や別の記録先を使用する場合は、起動時にパスを指定します。

```sh
AGENT_USAGE_HOOK_SPOOL="$HOME/Library/Application Support/Runfacet/Managed Codex/hook.sqlite3" \
  ./scripts/run-local.sh
```

`AGENT_USAGE_PORT` を設定した場合はブラウザでも同じポートを使用します。サーバーはループバックで待ち受けます。Overviewで3hを選び、新しい使用量が表示されることを確認してください。Webサーバーを停止するにはターミナルでCtrl-Cを押します。Webサーバーを停止してもCodexの記録用Hookは登録されたまま動作します。

<a name="optional-source-selection"></a>

### 任意のデータソース選択

Session logsを使うと、端末内のCodexログに残っている以前の使用量も確認できます。この読込機能は非公式のログ形式に依存し、Codexの更新により読み取れなくなる場合があります。このデータは自己責任で利用してください。

Web版のSettings → Data sourceでデータソースの選択を有効にするには以下のようにダッシュボードを起動します。

```sh
AGENT_USAGE_SELECTABLE_SOURCES=1 ./scripts/run-local.sh
```

最初からSession logsを使う場合は以下のように起動します。

```sh
AGENT_USAGE_SOURCE=session-jsonl ./scripts/run-local.sh
```

Session logsの既定のディレクトリは `~/.codex/sessions` です。別のディレクトリを指定する場合は `CODEX_SESSIONS_DIR` を使用してください。Mac版のSession logsには、対応形式の保存済みスナップショットと設定が必要です。個別の設定方法は[Mac版の読み取り専用ソース設定](development/USAGE_SOURCES.ja.md#switch-between-configured-sources-in-settings)を参照してください。派生データは元のログと別の場所に保存してください。

<a name="optional-opentelemetry-metadata"></a>

## 任意のOpenTelemetryメタデータ

Codex Hookから使用量のカウンターを取得します。Runfacetは追加で、Codexからローカルに取得される必要最小限のOpenTelemetryメタデータをHook記録に照合し、推論強度などを補足できます。照合できない情報、矛盾した情報、欠損した情報はUnknownと表示されます。

Web版ではCodexのOTLPログエクスポーターをローカルサーバーの `/v1/logs` エンドポイント（既定は `http://127.0.0.1:8765/v1/logs`）へ向けます。ローカルのレシーバーはHookソースの使用時に既定で有効です。無効にする場合は起動時に `AGENT_USAGE_CODEX_OTEL_INGEST=0` を設定してください。

前述の手動Hookコマンドに `--capture-turn-id` を追加すると、照合に使うハッシュ化されたturn識別子を保存できます。変更後のHookはCodexで再確認し、信頼を承認してください。対応するローカルOTLP JSON Linesエクスポートを使用する場合は、収集側の環境変数 `AGENT_USAGE_CODEX_OTEL_LOG` に指定する方法もあります。詳細は[使用量データソースとテレメトリーの設定](development/USAGE_SOURCES.ja.md)をご参照ください。エクスポーターは端末内で使用し、テレメトリーは使用量メタデータに限定してください。

<a name="updating-or-reinstalling-the-mac-app"></a>

## Mac版のアップデート・再インストール

Runfacetを終了し、Finderの「アプリケーション」で `Runfacet.app` を新しい版に置き換えて起動します。既存Hookの登録コマンドが有効なままになるように、従来と同じ場所にアプリを配置してください。アプリの場所または記録用コマンドを変更した場合は、Runfacetを再接続し、CodexでHookの信頼を確認し直します。アクティビティ（Activity）でバックグラウンドの履歴収集が有効なことを確認し、次の記録が取得できることを確認してください。

Runfacetが管理する使用量の保存先はアプリ本体とは別の `~/Library/Application Support/Runfacet/Managed Codex` です。利用枠の履歴は `~/Library/Application Support/Runfacet/Codex Usage Limits` に保存されます。アプリ本体を置き換えてもこれらのファイルは保持されます。先にアンインストールする場合は、Prepare to Uninstallでデータと設定を保持する選択肢が表示されたら選択します。

- Codex Hookは保存済みの記録を最大72時間・50,000リクエスト試行まで読み直せます。記録されなかったリクエストや削除済みの記録は復元できません。
- Session logsは元のログファイルが残っていて対応形式であれば読み直せます。表示対象は直近最大72時間です。
- 利用枠履歴は保存済みの観測値に基づきます。過去の利用枠をCodexから遡って再取得することはできません。

### Mac版データのバックアップと復元

`~/Library/Application Support/Runfacet` をフォルダ単位で保持します。ここにはRunfacetが管理する使用量、料金・接続設定、利用枠履歴が保存されます（それぞれ存在する場合）。通常のアップデートやデータを保持するアンインストールでは、このフォルダがそのまま残ります。

アンインストール前には、Activityで利用枠の記録を停止し、Prepare to Uninstallが表示される場合は保存済みの使用量と設定を保持する選択肢を選びます。手動で設定した場合はRunfacetの記録用Hookだけを外します。Runfacetを終了します。`Runfacet` フォルダを丸ごと、他のユーザーがアクセスできないバックアップ先へコピーします。手動で設定した外部の収集ファイル・料金ファイルやCodexの元のSession logsは、設定済みの保存先で個別に保持してください。このフォルダにはmacOSのアプリ設定のすべてやCodexのチャット本体は含まれません。

同じmacOSユーザーアカウントでバックアップを復元するには、次の手順に従います。

1. Runfacetの利用枠の記録を停止し、アプリを終了します。
2. Finderの「移動」→「フォルダへ移動」で `~/Library/Application Support/` を開きます。保存した `Runfacet` フォルダを、フォルダ構造とアクセス権を維持したまま元の場所へコピーします。すでに新しいデータがある場合は、上書きする前に別途退避します。データベースや履歴ファイルを個別に混ぜないでください。
3. Runfacetを元の場所へ再インストールして起動し、必要に応じてCodexに再接続し、CodexでHookの信頼を確認します。利用枠を記録する場合は記録を有効にし、次の記録が取得できることを確認します。

管理データには絶対パスの参照が含まれるため、この手順は同じアカウントと保存先への復元を対象とします。別のmacOSユーザーやMacへの移行は、別途設定と動作確認が必要です。

<a name="managing-local-data"></a>

## ローカルデータの管理

- Codex Hookは信頼承認後から新しいリクエストを記録します。記録の保持範囲は最大72時間・50,000リクエスト試行です。Session logsと利用枠履歴にはそれぞれ別の保存先と保持条件があります。
- Webサーバーは派生データベースと料金プロファイルを書き込みます。別の場所を使用する場合は `AGENT_USAGE_DB` にチェックアウト先の外にあるデータベースのパスを指定します。Session logsの独自の料金プロファイルには `AGENT_USAGE_PRICING_PROFILE` を使用します。
- Mac版の「設定」→「データとプライバシー」にDisconnect CodexまたはDelete Saved Usageが表示されている場合は、それらを使ってアプリが管理する記録を操作できます。手動設定の場合はRunfacetの記録用グループのみをCodexのユーザーHook設定ファイルから外すと記録が停止します。他のHookは保持してください。
- Mac版をアンインストールする前にアクティビティ（Activity）で利用枠の記録を停止してください。Prepare to Uninstallが表示されている場合は使用し、手動登録した場合は記録用Hookのエントリを外します。アプリを終了してゴミ箱へ移動します。手動記録した既存のファイルは後で使うために保持できます。
- Codexのチャット本体やSession logsはRunfacet管理下の記録とは別です。[プライバシーとデータの取り扱い](PRIVACY.ja.md)をご覧ください。

<a name="troubleshooting"></a>

## トラブルシューティング

| 症状 | 確認すること |
| --- | --- |
| 使用量を待機中、または概況（Overview）が空 | CodexでHookの信頼承認を確認し、ローカルチャットで新規リクエストを完了して、そのリクエストが含まれる期間を選択します。 |
| Hookが見つからない | CodexのユーザーHook設定ファイルとコマンドのパスを確認します。Codexを開き直し、Hooksを確認します。 |
| Runfacetの記録用Hookが2つ表示される | 管理下または手動の既存登録を確認し、記録用Hookを1つだけ残します。 |
| Web版にサンプルデータが表示される、または接続できない | ローカルサーバーが起動しているか、ポートとアドレスが一致しているか、指定した記録先を利用できるか確認します。 |
| Effortが欠けている | 任意のOpenTelemetryの設定を確認します。照合できる情報がない場合、EffortはUnknownになります。 |
| 利用枠を取得できない | 対応するCodex CLIとChatGPTへのサインインを確認します。バックグラウンド記録ではログイン項目でのRunfacetの承認も確認します。 |
| Session logsのデータが欠けている | 非公式ソースはCodexのログ形式とローカルに残っている履歴に依存します。今後の使用量の記録にはCodex Hookに切り替えてください。 |
| 推定費用が請求額と異なる | RunfacetはAPI料金換算の単価と、単価が確認できたトークンを使って計算します。サブスクリプション料金と実際の請求額は別です。 |
