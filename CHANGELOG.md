# Changelog

All notable changes to this project are documented here. The project follows
[Semantic Versioning](https://semver.org/). The agents schema contract has its own
integer `spec_version` (dev/SPEC.md section 11).

## 0.4.2 — 2026-12-08

Spec version 2 (unchanged).

### Changed

- **`init` config template shows the `semantic_layer` block.** The generated
  `agents_schema.yml` now has a commented-out `semantic_layer` block with `host` and
  `environment_id`. These settings tell agents where to run metrics through the dbt MCP
  server. Defaults are unchanged.

## 0.4.1 — 2026-12-08

Spec version 2 (unchanged).

### Fixed

- **Snowflake, Databricks and DuckDB publishes no longer need the right to create
  schemas when the agents schema already exists**, as for BigQuery in 0.4.0. Each writer
  looks the schema up in `information_schema.schemata` and runs `CREATE SCHEMA` only
  when it is missing: Snowflake matches the name exactly, as it is quoted; Databricks and
  DuckDB match it case-insensitively. A missing schema that cannot be created fails with
  a message naming the grants to apply.

### Changed

- **Docs: set up the schema and grants first.** The implementation guide has a new
  "Set up a project, step by step" section: choose and create the agents schema, create
  one publishing identity and grant it access to that schema only, grant agents read
  access, then add credentials, `parse_target` and CI.
  - **Warehouse permissions** now leads with "create the schema yourself" for every
    warehouse. The optional schema-creation grant is listed separately. It adds
    read-access grants for agents, and explains why projects sharing a schema should
    use one publishing identity.
  - **README quick start** has a step for the schema and the publishing identity.
  - **Troubleshooting** covers the missing-schema and `ALTER TABLE` ownership errors.
- The files `init` writes point at the setup steps.

## 0.4.0 — 2026-12-08

Spec version **2**: six new tables and five new `DBT_PROJECT` columns for the dbt
Semantic Layer. Upgrade every publisher that writes to a shared agents schema: a 0.3.x
publisher refuses (exit 2) once a 0.4.0 publish has written `spec_version` 2. Existing
tables are migrated in place (new columns added, new tables created).

### Added

- **dbt Semantic Layer publishing.** When `semantic_manifest.json` sits next to the
  manifest (`dbt parse` writes both; CI needs no change), each publish writes
  `DBT_SEMANTIC_MODEL`, `DBT_SEMANTIC_ENTITY`, `DBT_SEMANTIC_DIMENSION`, `DBT_METRIC`,
  `DBT_SAVED_QUERY` and `DBT_METRIC_GROUP_BY`, the names valid in `group_by` and `where`
  for each metric. Agents find a metric and build a `query_metrics` request for the dbt
  MCP server from one SQL query. Reads both the newer semantic layer YAML and the older
  measure-based one.
- **`semantic_layer` config:** `publish`, `group_by`, and the non-secret `host` and
  `environment_id` of the dbt platform deployment that serves the metrics, published in
  `DBT_PROJECT` and the project overview.
- **ROOT `semantic_layer`** and a "Governed metrics" section in every built-in analyst
  skill: use the Semantic Layer for metric questions, SQL on models only as a fallback.
- **Rules:** `semantic_manifest_missing` (warning), `semantic_manifest_mismatch` (error:
  the semantic manifest and manifest come from different parses), `missing_metric_description`
  (warning), and the hard error `semantic_manifest_invalid`.
- **`--semantic-manifest`** on every command, and **`fetch-manifest --with-semantic-manifest`**
  to publish exactly what a dbt platform job deployed.

### Fixed

- **BigQuery publishes no longer need `bigquery.datasets.create`** when the agents
  dataset already exists. BigQuery checks that project-level permission for every
  `CREATE SCHEMA IF NOT EXISTS`, even for an existing dataset, so a publisher scoped to
  its one dataset failed with 403. The writer now looks the dataset up first (needs only
  `bigquery.datasets.get`, granted by any dataset-level role) and runs `CREATE SCHEMA`
  only when it is missing; a missing dataset without create rights fails with a message
  that says how to fix it. The documented permissions (implementation guide) are now
  what the writer actually needs.

## 0.3.1 — 2026-12-03

Spec version 1 (unchanged). CI-only: no package code or behaviour changes.

### Changed

- **GitHub Actions run on Node.js 24.** The reusable workflow uses
  `actions/checkout@v7` and `actions/setup-python@v7` (were `@v4` and `@v5`, which
  target the deprecated Node.js 20 and print a runner warning on every caller's run).
  The repository's own CI uses `actions/checkout@v7` and `astral-sh/setup-uv@v10.4.2`.

## 0.3.0 — 2026-12-03

Spec version 1 (unchanged): no table or column changes. Callers that do not set
`dbt-fusion-version` now get the installer's `stable` channel instead of `2.0.0`.

### Added

- **`column_meta: inherit_model`** (config, default `as_parsed`). dbt-core and dbt
  Fusion 2.0+ do not copy a model's `meta` onto its columns; early Fusion previews did.
  With `inherit_model`, each published column's `meta` is the model's `meta` merged under
  the column's own (column keys win), whatever engine parsed the manifest.
- **`column_meta_incomplete` rule** (default `off`): one finding per published model that
  has `meta` while some of its columns have none, naming the count and up to five
  columns. Set it to `error` when every column of such a model should carry `meta`.

### Changed

- **`dbt-fusion-version` defaults to `stable`** in the GitHub workflow and GitLab
  template: the installer's release channel, resolved through
  `public.cdn.getdbt.com/fs/versions.json` on every run. Set an exact version such as
  `2.0.14` to pin it.
- `column_meta_missing` message and docs no longer say dbt Fusion copies model `meta`
  to columns; they name the two fixes (column `meta` in YAML, or
  `column_meta: inherit_model`).

## 0.2.3 — 2026-11-20

Spec version 1 (unchanged). Documentation and demos only; no code or behaviour changes
from 0.2.2 beyond the guide's new path in one error message and the `init` template
comment.

### Added

- `scripts/demo_multi_project.sh`: a second DuckDB demo that checks the sharing
  guarantees with the real CLI. A dry run connects to nothing; republishing or
  unpublishing one project leaves another's rows byte-identical (an MD5 fingerprint
  over all six tables); another repository using the same project key is refused with
  exit 4. It exits non-zero if any guarantee fails, and runs in `make verify`.

### Changed

- The partner guide is now the implementation guide: `docs/implementation-guide.md`.
- README and guide rewritten for teams adding an agents schema to their own dbt project.
  The install explains that one package serves every warehouse, and the bracketed name
  only adds that warehouse's driver. "Migrating from the dbt Labs tool" moved to the end
  of the guide, marked optional.
- README and guide: CI runs `dbt parse` to build a fresh `manifest.json`, so the
  manifest never has to be committed.
- Example callers and the implementation guide pin `v0.2.3`.

## 0.2.2 — 2026-11-19

Spec version 1 (unchanged). Documentation and repository layout only; no code or
behaviour changes from 0.2.1.

### Added

- Partner guide: "What gets published", covering the six tables, their columns, the
  `ROOT` keys, and example queries.

### Changed

- README rewritten for users: what it does, quick start, documentation, local demo.
- Partner guide: Install leads with the git install, since the package is not on PyPI.
- The build kit (spec, plan, build log, goals, headless runners) moved from `docs/` and
  `scripts/` to `dev/`. None of it is needed to use the tool. The spec's path is now
  `dev/SPEC.md`.
- Example callers and the partner guide pin `v0.2.2`.

## 0.2.1 — 2026-11-19

Spec version 1 (unchanged). No code or behaviour changes from 0.2.0.

### Added

- MIT `LICENSE`, declared in the package metadata.
- README notice: this is a personal, temporary project, not an official Fivetran or
  dbt Labs product, and it may be removed once an official replacement exists.

### Changed

- Partner guide: removed the stale "rule does not report findings yet" note for
  `measured_values_in_context`, and replaced an `allow` example that is now built in.
- Example callers and the partner guide pin `v0.2.1`.

## 0.2.0 — 2026-11-18

Spec version 1 (unchanged). CI parse and published-context checks.

### Changed

- **The GitHub workflow and GitLab template now parse with dbt Fusion by default.**
  Callers that do not set `dbt-engine` (GitLab: `dbt_engine`) switch from dbt-core to
  dbt Fusion, which copies model `meta` to columns. Set `dbt-engine: core` to restore
  the 0.1 behaviour. The default `dbt-fusion-version` is `2.0.0`; it is installed with
  the official installer (`public.cdn.getdbt.com/fs/install/install.sh`).
- **GitHub: `WAREHOUSE_CREDENTIALS` reaches only the publish steps.** The parse profile
  is no longer built from it. A 0.1 caller must add `parse_target` to the environment
  (recommended) or pass `DBT_PROFILES_YML`; otherwise the profile step fails and says
  so. GitLab still accepts the credentials-based profile.
- Both wrappers run `dbt parse --no-partial-parse`, run `check --env <environment>`, and
  run `publish --dry-run` before every publish.
- The GitHub example caller is one job: `check` on pull requests and `publish` on push
  to `main` or a manual run, filtered by `paths`. Checks of a pull request cancel each
  other; publishes share one queue that is never cancelled.

### Added

- `environments.<name>.parse_target` in `agents_schema.yml`: the production database
  and schema for `dbt parse` in CI.
- `write-parse-profile --env NAME`: a placeholder profile from `parse_target` that needs
  no credential and never reads `WAREHOUSE_CREDENTIALS`.
- `check --env NAME`, and the rules `manifest_target_mismatch` (error; also run by
  `publish --env` before it connects), `manifest_empty` (error) and
  `column_meta_missing` (off).
- `check.measured_values` settings (`min_number`, `allow`, `exempt`, `count_nouns`) and
  the `measured_values_in_context` rule (warning): flags row counts, ratios and other
  measured values in model and column descriptions and `meta`, and in skill files.
  Standard identifiers such as "ISO 4217" or "RFC 3339" are allowed built in.
- GitHub workflow inputs `warehouse`, `dbt-engine`, `dbt-fusion-version`,
  `package-spec`, `parse-env`, and the secret `PACKAGE_REPO_TOKEN`. `dbt-adapter` and
  `package-version` are now optional; a 0.1 caller keeps validating.
- GitLab template inputs `warehouse`, `dbt_engine`, `dbt_fusion_version`,
  `package_spec`.

### Fixed

- `write-parse-profile --env` for DuckDB honours `parse_target.database`: the profile
  path becomes `<database>.duckdb`, so the parsed catalog name matches and
  `manifest_target_mismatch` passes.
- `check --env` with an invalid `agents_schema.yml` reports the `config_invalid`
  findings instead of "environment is not defined".

## 0.1.0 — 2026-11-18

First release. Spec version 1.

### Added

- `dbt-agents-schema` CLI: `check`, `publish`, `unpublish`, `init`, `fetch-manifest`,
  `write-parse-profile`, `--version`.
- Multi-project agents schema: every `DBT_*` and `SKILL_USE` row carries `project`, and a
  publish replaces only its own project's rows (and its `ROOT` keys). New `DBT_PROJECT`
  table. The dbt Labs `agents_schema` table and column names are kept, and tables it
  created are migrated in place (`ADD COLUMN`; legacy `project IS NULL` rows removed).
- Writers for Snowflake, BigQuery and Databricks, plus DuckDB for local use and tests.
  The swap is transactional on Snowflake, BigQuery and DuckDB, and atomic per table
  (`INSERT INTO ... REPLACE WHERE`) on Databricks.
- Guards: the ownership guard on `repo_url` (exit 4, `--force-takeover`), the spec
  version guard, `--dry-run`.
- `agents_schema.yml` config with a JSON Schema, environments with `env` or
  `dbt_profile` credentials, and schema/database templates.
- Check engine with hard errors and configurable rules, including
  `sampled_values_in_description` and skill `uses` resolution. Output formats: text,
  JSON, GitHub annotations, GitLab Code Quality.
- A built-in analyst skill per warehouse dialect, published as
  `skill/dbt-agents-schema-analyst`.
- CI wrappers: a GitHub reusable workflow, a GitLab CI template, a pre-commit hook, and
  example callers.
- `fetch-manifest` for dbt platform jobs (Administrative API v2).
- Partner guide (`docs/partner-guide.md`) with a config reference generated from the
  schema, and an end-to-end DuckDB demo (`scripts/demo_duckdb.sh`).

### Known deviations awaiting approval

- SPEC CHANGE PROPOSALS A–D in `dev/PROGRESS.md`: the `schema` key for
  `write-parse-profile`, the GitLab File-type credentials variable, the GitLab `mode: auto`
  input, and uppercase Snowflake column names.
