# Installing the Windows beta

FalconBroom is available for Windows as proprietary pre-release software for personal or internal business evaluation.

1. Visit [GitHub Releases](https://github.com/elipaulcastaneda/FalconBroom/releases).
2. Select the Windows x64 setup executable and corresponding SHA-256 checksum file for the release you intend to test, and review the release notes. For a locally built installer, use the matching checksum file supplied with that build; local builds are not necessarily identical to published releases.
3. Compare the downloaded installer's SHA-256 checksum with the published checksum. A checksum from the same source does not authenticate the publisher. The current source release checklist notes that installer code signing is not yet configured; verify publisher authenticity before executing software.
4. Run the installer only if you trust the publisher and the file. Follow the installer and application prompts.
5. Evaluate the app using [synthetic sample data](../samples/demo/customers.csv), retain original files, and verify results.

The installed beta may not contain newer source-branch features. The app may require online account verification and optional remote services. Do not use sensitive or regulated data for beta evaluation. See the [desktop user guide](desktop-user-guide.md) for the Windows app. Browser-app usage and its separate Windows folder helper are documented in the [browser user guide](browser-user-guide.md) and [helper guide](local-folder-helper.md); these require the browser/API features to be deployed and are not installed by the desktop installer.

To calculate a downloaded file's checksum in PowerShell, replace the example
path with the actual installer path:

```powershell
Get-FileHash -LiteralPath 'C:\Downloads\FalconBroom_0.1.2_x64-setup.exe' -Algorithm SHA256
```

Compare the displayed hash with the entry for that exact filename in
`SHA256SUMS.txt`. Do not run the installer if the hashes differ.

See the [beta license](../LICENSE), [test-data policy](../PRIVACY.md), [draft privacy notice](customer-privacy-notice-draft.md), and [security notes](security.md). Developers building from source should follow the [development guide](development.md).
