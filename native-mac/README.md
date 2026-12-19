# Runfacet for macOS

[日本語](README.ja.md)

See the [installation and setup guide](../docs/SETUP.md#mac-app) for the app,
Codex integration, local data, and compatible systems.

## Build the app

On Apple silicon with Xcode's command-line tools and the macOS SDK installed,
download the pinned CPython standalone archive documented in the
[native third-party notices](THIRD_PARTY_NOTICES.md). The release command
verifies the archive, builds the app with a trimmed Python runtime, includes
license notices, applies an ad hoc signature, and produces the ZIP and SHA-256:

```sh
mkdir -p dist
sh native-mac/package-macos.sh /path/to/cpython-install_only.tar.gz dist
```

Run Swift tests from the repository root with
`swift test --package-path native-mac -c release`. To test a synthetic app, extract
the pinned runtime and build with `synthetic` mode. Then run the helper check
using the Web development environment:

```sh
mkdir -p build/synthetic
sh native-mac/build-synthetic-helper.sh /path/to/python build/synthetic synthetic
codesign --force --sign - 'build/synthetic/Runfacet Synthetic.app'
uv run --extra dev python native-mac/verify-synthetic-helper.py 'build/synthetic/Runfacet Synthetic.app'
```

The app uses an independent local synthetic data set in that mode. See
[usage sources and telemetry](../docs/development/USAGE_SOURCES.md) for optional data-source configuration.
