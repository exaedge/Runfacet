# Runfacet for macOS

[English](README.md)

アプリ、Codexとの連携、ローカルデータ、対応環境については[インストールと設定ガイド](../docs/SETUP.ja.md#mac-app)を参照してください。

<a name="build-the-app"></a>

## アプリをビルドする

XcodeのコマンドラインツールとmacOS SDKがインストールされたApple SiliconのMacで、[Mac版のサードパーティ通知](THIRD_PARTY_NOTICES.ja.md)に記載された指定バージョンのCPythonスタンドアロンアーカイブをダウンロードします。配布用コマンドはアーカイブの検証、必要なPythonランタイムを含むアプリのビルド、ライセンス通知の同梱、ad hoc署名を行い、ZIPとSHA-256を生成します。

```sh
mkdir -p dist
sh native-mac/package-macos.sh /path/to/cpython-install_only.tar.gz dist
```

リポジトリのルートから `swift test --package-path native-mac -c release` を使ってSwiftテストを実行します。合成データ用アプリをテストする場合は、指定ランタイムを展開して `synthetic` モードでビルドした後、Web開発環境でヘルパーを検証します。

```sh
mkdir -p build/synthetic
sh native-mac/build-synthetic-helper.sh /path/to/python build/synthetic synthetic
codesign --force --sign - 'build/synthetic/Runfacet Synthetic.app'
uv run --extra dev python native-mac/verify-synthetic-helper.py 'build/synthetic/Runfacet Synthetic.app'
```

このモードでは独立したローカル合成データを使用します。任意のデータソース設定は[使用量データソースとテレメトリー](../docs/development/USAGE_SOURCES.ja.md)をご覧ください。
