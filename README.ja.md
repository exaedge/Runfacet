![Runfacet — トークンのあしあと。](docs/images/header.png)

# Runfacet by ExaEdge

[English](README.md)

トークンのあしあと。

Runfacetは、AIコーディングエージェントの使用量を可視化するmacOSネイティブアプリです。
フルダッシュボードでは、プロジェクトやモデルごとのトークン使用量とAPI料金換算の推定費用を比較できます。メニューバーからは直近の使用量をひと目で確認できます。

使用データはMac内に保存し、収集・分析・表示もローカルで完結します。通常の使用量の記録と可視化に外部通信やクラウドサービスは不要です。

RunfacetはExaEdgeが独自に開発するプロジェクトであり、OpenAIおよびAnthropicとの提携・協賛・公認関係はありません。

対応エージェント

- Codex（ChatGPTデスクトップアプリ）
- Codex CLI
- [Claude Code（プレビュー）](docs/SETUP.ja.md#claude-code)

Claude Codeをお使いの方へ。表示された使用量は実感と合っていましたか？ 役に立った点や、集計に違和感があった場面をぜひ[GitHub Issues](https://github.com/exaedge/Runfacet/issues/new)で教えてください。会話本文やログ、メールアドレスは掲載しないでください。

[Mac版をダウンロード](https://github.com/exaedge/Runfacet/releases/latest) · [インストールガイド](docs/SETUP.ja.md#install-the-mac-release)

## 主な機能

- 概況（Overview） — プロジェクト、モデル、推論強度ごとにトークン使用量とAPI料金換算の推定費用を時系列で比較できます。最短30分から直近72時間までの使用量を分析できます。

  ![概況の使用量グラフ](docs/images/overview-timeline.png)
- アクティビティ（Activity） — 時間帯別のヒートマップで使用量のピークを確認できます。Codexの利用枠、残量、リセット時刻、クレジット残高も表示し、15分間隔の記録を有効にすると利用枠の履歴を確認できます。

  <table>
    <tr>
      <th scope="col">使用量のヒートマップ</th>
      <th scope="col">5時間枠・週間枠</th>
    </tr>
    <tr>
      <td width="50%" valign="top"><a href="docs/images/activity-heatmap.png"><img src="docs/images/activity-heatmap.png" alt="アクティビティのヒートマップ（合成データ）"></a></td>
      <td width="50%" valign="top"><a href="docs/images/activity-usage-limits.png"><img src="docs/images/activity-usage-limits.png" alt="5時間枠と週間枠（合成データ）"></a></td>
    </tr>
  </table>

- 会話（Conversations） — 個々の会話について、入力・出力・キャッシュ・推論トークン、推定費用、取得可能なヘルス指標を確認できます。Session logsを使うと、サイドチャットやサブエージェントも調べられます。

  ![会話の一覧と明細](docs/images/conversations.png)
- コンパクト表示（Compact） — macOSのメニューバーから使用量をすぐに確認できます。既定の更新間隔は1分で、フルダッシュボードにも切り替えられます。

Mac版は英語、日本語、ベトナム語に対応しています。

## はじめに

Mac版はmacOS 15以降のApple Silicon搭載Mac（arm64）が対象です。Intel Macは非対応です。[動作環境と確認済み環境](docs/SETUP.ja.md#compatibility)を参照してください。

GitHubの[Releases](https://github.com/exaedge/Runfacet/releases/latest)からMac用ZIPをダウンロードし、Runfacetをアプリケーションフォルダに移動します。[インストールと設定ガイド（日本語）](docs/SETUP.ja.md)で、初回起動、チェックサム確認、Codex接続の手順を案内しています。

### Codex Hookの設定

Runfacetの既定のデータソースはCodex Hookです。ユーザー単位の記録用HookをCodexで確認・承認すると、それ以降のモデルリクエストの使用量を記録できるようになります。
[Mac版の設定手順](docs/SETUP.ja.md#connect-codex)を参照してください。1つのCodex環境につき、Runfacetの記録用Hookは1つだけ登録してください。

Session logsは、端末内のCodexログに残っている過去の使用量を参照するための任意のデータソースです。公式サポートの対象外である内部形式に依存しているため、Codexの更新によってデータの一部または全部を読み取れなくなる場合があります。このデータは自己責任で利用してください。
OpenTelemetryのメタデータを任意で利用すると、Hookの記録に推論強度の情報を補足できます。

## データは端末内に保存

- Runfacetはトークン数、モデル名、日時などの構造化された使用メタデータを端末内に保存します。プロンプト、応答本文、推論の本文、ツール出力、シェルのスナップショット、認証情報は使用データの保存対象から除外しています。
- Session logsへのアクセスは読み取り専用です。Webサーバーはループバックに限定して待ち受けます。通常の使用量収集・分析・ダッシュボード更新に外部通信は不要です。任意の利用枠表示機能は、ローカルのCodex CLIと既存のサインイン情報を使って利用枠を取得するため、OpenAIと通信する場合があります。 Mac版で料金カタログの更新を確認すると、GitHubから料金表を取得します。自動確認は初期設定でオフです。
- 推定費用は、単価が確認できるトークンをAPI料金に換算した金額です。サブスクリプション料金と実際の請求額は別です。
- プロジェクト名、タスク名、使用状況には機密情報が含まれる場合があります。これらの情報を含むローカルデータベース、ログ、スクリーンショットの取り扱いには注意してください。

詳しくは[プライバシーとデータの取り扱い](docs/PRIVACY.ja.md)を参照してください。

## Web版

使用データをブラウザから参照するための補助機能として、ローカルで動作するWebダッシュボードも用意しています。UIは英語です。[Web版の導入](docs/SETUP.ja.md#web-dashboard)と[Hookの手動登録例](docs/SETUP.ja.md#manual-codex-hook-registration)を参照してください。

## ドキュメント

- [インストールと設定](docs/SETUP.ja.md) · [製品ロードマップ](docs/PUBLIC_ROADMAP.ja.md) · [リリースノート](CHANGELOG.ja.md)
- [データの保持期間](docs/RECENT_WINDOW.ja.md) · [料金](docs/PRICING.ja.md) · [プライバシー](docs/PRIVACY.ja.md)
- [セキュリティポリシー](SECURITY.ja.md) · [サードパーティ通知](THIRD_PARTY_NOTICES.ja.md)

### 開発者向け

- [開発者ガイド](docs/development/README.ja.md) · [コントリビューションガイド](CONTRIBUTING.ja.md)

## ライセンス

RunfacetはApache-2.0ライセンスのオープンソースソフトウェアです。
