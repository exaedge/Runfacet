# Runfacet developer guide

[日本語](README.ja.md) · [User setup](../SETUP.md)

## Development references

- [Contributing](../../CONTRIBUTING.md) · [Contributor instructions](../../AGENTS.md) · [Frontend standards](frontend-standards.md)
- [API reference](API_CONTRACT.md) · [Usage sources and telemetry](USAGE_SOURCES.md) · [Task report CLI](TASK_REPORT.md)
- [Mac development and packaging](../../native-mac/README.md)

## Build from source

Use an Apple silicon Mac with Xcode and the macOS SDK.

Clone this repository using its GitHub Code menu. Open a terminal in the
checkout. Extract the CPython standalone archive specified in the [Mac runtime notices](../../native-mac/THIRD_PARTY_NOTICES.md). Use the directory containing `bin/python3.13` and `lib/`
as the first argument below.

```sh
mkdir -p build/local-mac
sh native-mac/build-synthetic-helper.sh \
  "/absolute/path/to/extracted/python" build/local-mac onboarding
```

The onboarding build produces `build/local-mac/Runfacet.app` with its local
Python helper. The output directory must exist and the destination app must
not already exist. For a local development build, sign and check the generated
bundle before opening it.

```sh
codesign --force --sign - build/local-mac/Runfacet.app
codesign --verify --deep --strict build/local-mac/Runfacet.app
```

Move the locally built app to a permanent location before connecting Codex,
then open it. The Hook uses the app's location to find the recorder.
The local build uses an ad hoc signature. Distribution signing, notarization,
and update behavior depend on the release channel.

## Development checks

From the checkout, after installing the locked dependencies:

```sh
uv run --extra dev pytest -q
pnpm test
pnpm build
swift test --package-path native-mac
```

The Swift tests require macOS. See [development checks](../../native-mac/README.md) for the Mac build.

Run `./scripts/verify-generated.sh` to verify the committed Web bundle and
third-party notices against regenerated output.

## Maintaining documentation

Update the English and Japanese editions together. Keep compatibility and verified environments in the setup guide, release-specific changes in the changelog, and the pricing catalog's sources in the pricing reference. Update dependency notices when their source manifests change.
