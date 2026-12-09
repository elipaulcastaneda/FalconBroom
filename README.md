# FalconBroom — Data Preparation Automation for Business Professionals

FalconBroom is a data preparation automation application designed for non-technical business professionals who need to clean, combine, transform and prepare data without building complex data pipelines or writing extensive code. It aims to reduce time spent on repetitive spreadsheet cleanup, inconsistent data formatting, data wrangling and preparation for business reporting and analysis.

**Status:** Pre-release Windows desktop beta for personal or internal business evaluation. The public repository is available under a proprietary [beta software license](LICENSE), not an open-source license.

[Official website](https://falconbroom.com/) · [Download the Windows beta](https://github.com/elipaulcastaneda/FalconBroom/releases) · [Installation guide](docs/installation.md)

## Who is FalconBroom for?

- Individual non-data business professionals, regardless of employer size
- Operations and administrative teams
- Finance and accounting professionals
- Sales and marketing teams
- Business analysts who frequently prepare spreadsheets and CSV data
- Small and midsize businesses, particularly organizations with 20–500 employees

## What can FalconBroom do?

The project is designed to support the following data preparation workflows:

- Profile datasets and identify data quality issues.
- Suggest data cleaning and transformation operations.
- Interpret natural-language data preparation instructions.
- Preview transformations before applying them.
- Combine data from multiple sources.
- Create reusable transformation recipes for repeatable workflows.
- Export prepared data for downstream reporting and analysis.

These describe the project's capabilities and intended workflows; the downloadable beta may differ from the current source branch. Consult the [published release](https://github.com/elipaulcastaneda/FalconBroom/releases) for available builds. Not every source connector or security feature documented in this repository is necessarily available in that installer.

## Getting started

1. Download the Windows beta installer from [GitHub Releases](https://github.com/elipaulcastaneda/FalconBroom/releases).
2. Read the [installation guide](docs/installation.md) and beta limitations before evaluating the app.
3. Try a synthetic dataset, such as [sample customer data](samples/demo/customers.csv). Keep a backup of the original.
4. In the app, use the Source tab to upload data, suggest or specify preparation steps, preview the results, and apply the recipe when satisfied. Review the output before relying on it.

## Documentation

| Guide | Description |
| --- | --- |
| [Installation](docs/installation.md) | Windows beta download and evaluation guidance |
| [Prompt guide](docs/prompt-guide.md) | Natural-language instructions and examples |
| [Supported sources](docs/supported-sources.md) | File uploads and backend source connectors |
| [Development](docs/development.md) | Architecture, backend and frontend setup, local development |
| [API reference](docs/api-reference.md) | Existing API examples and interactive API documentation |
| [Building](docs/building.md) | Packaging notes and installer build guidance |
| [Security](docs/security.md) | Current-source security notes, limitations and release checks |

## Beta limitations and privacy

Use synthetic or non-sensitive data during evaluation. The software is pre-release and may contain bugs or lose data; keep backups and verify outputs. Online authentication and optional remote services may be involved. Do not assume that all data stays local, that the beta is suitable for regulated or sensitive information, or that features described on the main branch are already available in a published installer.

See the [test-data policy](PRIVACY.md), [draft customer privacy notice](docs/customer-privacy-notice-draft.md), and [security notes](docs/security.md) for details. The draft notice is not a finalized customer privacy policy.

## License

FalconBroom is proprietary beta software. See [LICENSE](LICENSE) for the terms of personal and internal business evaluation.
