# Runfacet for macOSのサードパーティ通知

[英語原文](THIRD_PARTY_NOTICES.md)

RunfacetはAstralの[python-build-standalone 20260127リリース](https://github.com/astral-sh/python-build-standalone/releases/tag/20260127)に含まれるCPython 3.13.11を同梱しています。Apple Silicon向けパッケージには `aarch64-apple-darwin-install_only` アーカイブ（SHA-256は `835af2197a3d77b515bfe141909e3c715d4b0913beb9af5dd247bbbba0195cdf`）を使用します。

配布物にはCPythonインタープリタ、標準ライブラリ、サードパーティ依存関係を静的リンクしたネイティブモジュールを含みます。CPythonと依存関係にはそれぞれのライセンスが適用されます。対応する上流の完全版アーカイブのライセンス原文は `python-runtime-licenses/` に収録しています（縮小した配布パッケージに含まれないコンポーネントの通知も含みます）。また、CPythonのライセンスはインタープリタとともに `SyntheticHelper/python/lib/python3.13/LICENSE.txt` に配置されます。

Runfacetの配布パッケージでは、同梱pipとその依存パッケージ、ensurepip、開発用ヘッダーと設定、Tcl/TkとそのPythonインターフェース、一部のドキュメントとテスト用モジュールを省いています。追加のPythonパッケージは含みません。対応するソースのビルド設定と依存関係の通知は上流プロジェクトが提供しています。[CPythonのライセンス](https://docs.python.org/3.13/license.html)と[python-build-standalone](https://github.com/astral-sh/python-build-standalone)も参照してください。
