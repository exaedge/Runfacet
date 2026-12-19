# Runfacet 開発者ガイド

[English](README.md) · [利用者向けセットアップ](../SETUP.ja.md)

## 開発資料

- [コントリビューションガイド](../../CONTRIBUTING.ja.md) · [実装時の注意事項](../../AGENTS.ja.md) · [フロントエンド実装基準](frontend-standards.ja.md)
- [API仕様](API_CONTRACT.ja.md) · [使用量データソースとテレメトリー](USAGE_SOURCES.ja.md) · [タスクレポートCLI](TASK_REPORT.ja.md)
- [Mac版の開発・配布パッケージ](../../native-mac/README.ja.md)

<a name="build-from-source"></a>

## ソースからビルドする

Apple Silicon搭載MacにmacOS SDKを含むXcodeを用意してください。

GitHubのCodeメニューからこのリポジトリをクローンし、チェックアウト先でターミナルを開きます。[Mac版のランタイム通知](../../native-mac/THIRD_PARTY_NOTICES.ja.md)で指定しているCPythonスタンドアロン配布アーカイブを展開します。下記の第1引数には `bin/python3.13` と `lib/` があるディレクトリを指定します。

```sh
mkdir -p build/local-mac
sh native-mac/build-synthetic-helper.sh \
  "/absolute/path/to/extracted/python" build/local-mac onboarding
```

オンボーディング用のビルドで、ローカルPythonヘルパーを同梱した `build/local-mac/Runfacet.app` が生成されます。出力先のディレクトリは作成済みで、出力先に同名のアプリが存在しない状態で実行してください。ローカル開発用ビルドを起動する前に署名し、生成されたバンドルを検証します。

```sh
codesign --force --sign - build/local-mac/Runfacet.app
codesign --verify --deep --strict build/local-mac/Runfacet.app
```

Codexとの接続前にビルドしたアプリを継続して使用する場所へ移動し、起動します。Hookはそのアプリの配置場所から記録用プログラムを参照します。ローカルビルドにはad hoc署名を用います。配布時の署名、公証、更新動作はリリースチャネルに依存します。

<a name="development-checks"></a>

## 開発時の検証

チェックアウト先でロック済みの依存関係をインストールした後、以下を実行します。

```sh
uv run --extra dev pytest -q
pnpm test
pnpm build
swift test --package-path native-mac
```

SwiftのテストにはmacOSが必要です。Mac版ビルドについては[開発時の検証](../../native-mac/README.ja.md)を参照してください。

`./scripts/verify-generated.sh` を実行すると、コミット済みのWebバンドルと第三者通知を再生成した出力と照合できます。

## ドキュメントの更新

英語版と日本語版を揃えて更新します。対応・動作確認環境はセットアップガイド、リリースごとの変更は変更履歴、料金表の出典は料金文書に記載します。依存関係の定義を変更したときはライセンス通知も更新します。
