# Installing the Windows beta

FalconBroom is available for Windows as proprietary pre-release software for personal or internal business evaluation.

1. Visit [GitHub Releases](https://github.com/elipaulcastaneda/FalconBroom/releases).
2. Select the published Windows x64 setup executable and review the release notes. The v0.1.1 release includes an installer and SHA-256 checksum file.
3. Compare the downloaded installer's SHA-256 checksum with the published checksum. A checksum from the same source does not authenticate the publisher. The current source release checklist notes that installer code signing is not yet configured; verify publisher authenticity before executing software.
4. Run the installer only if you trust the publisher and the file. Follow the installer and application prompts.
5. Evaluate the app using [synthetic sample data](../samples/demo/customers.csv), retain original files, and verify results.

The installed beta may not contain newer source-branch features. The app may require online account verification and optional remote services. Do not use sensitive or regulated data for beta evaluation.

See the [beta license](../LICENSE), [test-data policy](../PRIVACY.md), [draft privacy notice](customer-privacy-notice-draft.md), and [security notes](security.md). Developers building from source should follow the [development guide](development.md).
