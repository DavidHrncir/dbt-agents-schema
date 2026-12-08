# dbt-agents-schema implementation guide

This guide covers dbt-agents-schema 0.4.1 (spec v2, which adds the dbt Semantic Layer tables). It is for teams adding an agents
schema to their own dbt project, so AI agents can find and query their data.

## What it does

`dbt-agents-schema` reads a dbt project's `target/manifest.json`, its
`semantic_manifest.json` and its markdown skill files, then writes them into an **agents
schema** in your warehouse: `ROOT`, `DBT_PROJECT`, `DBT_MODEL`, `DBT_COLUMN`,
`DBT_DEPENDENCY` and `SKILL_USE`, plus six dbt Semantic Layer tables (see
[What gets published](#what-gets-published)). You choose the schema's name and the
warehouse. Agents query those tables with plain SQL to find models, columns, lineage,
skills and governed metrics.

Every row has a `project` key. Each publish replaces **only its own project's rows**, so
any number of dbt projects (finance, marketing, ...) can publish into one agents schema.

- Warehouses: Snowflake, BigQuery, Databricks. (DuckDB also works, for trying it
  locally.)
- dbt runtimes: dbt v1 (dbt-core), dbt v2 (Fusion) and dbt platform. CI runs
  `dbt parse` to build a fresh `manifest.json` on every run, so the manifest never has
  to be committed. Locally, run `dbt parse` yourself, or pass `check --parse`.
- CI: a reusable GitHub Actions workflow and a GitLab CI template. Both are thin
  wrappers around the CLI.
- A built-in analyst skill (`skill/dbt-agents-schema-analyst` in `ROOT`) teaches agents
  how to query the schema in your warehouse's SQL dialect.

A publish goes: load config and manifest, check, plan, connect, ensure tables, ownership
guard, swap, report. On Snowflake, BigQuery and DuckDB the swap runs in one transaction.
On Databricks each table is replaced with one atomic `INSERT INTO ... REPLACE WHERE`
statement. A failed publish on Snowflake, BigQuery or DuckDB leaves the previous rows in
place. On Databricks some tables may already hold the new rows; publishing again
completes the swap.

## Set up a project, step by step

Do these in order. Steps 2 to 5 are done once per agents schema by someone who can
create schemas and grant access; every later project that shares the schema starts at
step 6.

1. **Install and initialise.** Install the package and run `init` in the dbt project
   root (see [Install](#install)). This writes `agents_schema.yml`, an example skill and
   the CI caller.
2. **Choose the agents schema.** Pick its name and where it lives: the Snowflake
   database, BigQuery project or Databricks catalog. Several dbt projects can share one
   agents schema; each needs its own `project` key. Write the name into
   `environments.prod.schema` (and `database`, unless the credentials' default is
   right) in `agents_schema.yml`. Names are matched as follows: Snowflake uppercases
   rendered names, BigQuery dataset names are case-sensitive, and Unity Catalog stores
   names in lowercase.
3. **Create the schema yourself**, with an administrator identity, before the first
   publish. The publisher never needs the right to create schemas when the schema
   already exists: it looks the schema up and runs `CREATE SCHEMA` only when it is
   missing.

   ```sql
   -- Snowflake
   CREATE SCHEMA IF NOT EXISTS ANALYTICS.AGENTS;
   -- Databricks (Unity Catalog)
   CREATE SCHEMA IF NOT EXISTS main.agents;
   ```

   ```bash
   # BigQuery: put the dataset in the location you set in WAREHOUSE_CREDENTIALS
   bq mk --dataset --location=US my-project:AGENTS
   ```

   DuckDB needs nothing: the publisher creates the schema in the database file.
4. **Create the CI publishing identity and grant it access to that schema only**: a
   Snowflake role and service user, a BigQuery service account, or a Databricks service
   principal. Use the grants in [Warehouse permissions](#warehouse-permissions). Use one
   publishing identity for every project that shares the schema: adding columns, which
   a spec upgrade does, needs ownership of the tables on Snowflake and Databricks.
5. **Grant agents read access** to the schema (see
   [Warehouse permissions](#warehouse-permissions)).
6. **Add the credentials to CI.** Build `WAREHOUSE_CREDENTIALS` for the publishing
   identity (shapes under [Credentials: `env`](#configuration-reference)) and add it as a
   repository secret (GitHub) or a protected File variable (GitLab).
7. **Add a production `parse_target`** to `environments.prod`, so CI parses against
   your production database and schema names (see
   [Production parse target](#production-parse-target)).
8. **Turn on CI** with the caller `init` wrote (see [GitHub setup](#github-setup) or
   [GitLab setup](#gitlab-setup)). If the project has a dbt Semantic Layer, also set
   `semantic_layer.host` and `semantic_layer.environment_id` (see
   [dbt Semantic Layer](#dbt-semantic-layer)).
9. **Check locally before merging**, the way CI does: parse against the production
   names with a placeholder profile, then check and dry-run.

   ```bash
   dbt-agents-schema write-parse-profile --env prod --out /tmp/agents-parse
   DBT_PROFILES_DIR=/tmp/agents-parse dbt parse --no-partial-parse
   dbt-agents-schema check --env prod
   dbt-agents-schema publish --env prod --dry-run   # what would be written; connects to nothing
   ```

   This overwrites `target/manifest.json`; run `dbt parse` again afterwards for your dev
   target.

10. **Merge and verify.** The merge publishes. Confirm the project's row:

    ```sql
    SELECT project, publisher_version, spec_version, published_at, model_count, metric_count
    FROM <database>.<agents schema>.DBT_PROJECT;
    ```

**Upgrading.** Every publisher that writes to a shared agents schema must run the same
spec version. When a release raises `spec_version`, upgrade all of them together: once a
newer publisher has written the schema, an older one exits 2.

## Install

Python 3.11 or later. The package is not on PyPI; install it from git at a release tag.
It is one package for every warehouse. The name in brackets adds the driver for the
warehouse you publish to:

```bash
pip install "dbt-agents-schema[snowflake] @ git+https://github.com/DavidHrncir/dbt-agents-schema@v0.4.1"
# or [bigquery] or [databricks]; for more than one: [snowflake,bigquery]
dbt-agents-schema --version
```

You install it locally to set up your dbt project and to check and publish to your own
development schema. CI installs it by itself; nothing on the runner needs setting up.

If you mirror the package into your own index, `pip install "dbt-agents-schema[snowflake]==0.4.1"`
works the same way.

If the driver for your warehouse is missing, the CLI exits 2 and prints the `pip install`
command to run.

To set up a project, run this in the dbt project root (next to `dbt_project.yml`):

```bash
dbt-agents-schema init --ci github     # or --ci gitlab, or --ci none
```

`init` writes `agents_schema.yml`, `agents/skills/example.md` and the CI caller file,
and prints a `.pre-commit-config.yaml` snippet. It never overwrites a file unless you
pass `--force`.

## Configuration reference

`agents_schema.yml` lives in the dbt project root. Pass `--config` to use another path.
Unknown keys are an error. If the file is absent every key takes its default, and
`check` reports `config_missing`.

```yaml
version: 1
project: finance
owner: data-platform@acme.com
description: Finance marts
include_packages: true
exclude_packages: []
column_meta: as_parsed
skills_dir: agents/skills
environments:
  prod:
    credentials: env
    database: ANALYTICS
    schema: AGENTS
    parse_target:            # production shape for `dbt parse` in CI (see below)
      type: snowflake
      database: ANALYTICS
      schema: FINANCE
  dev:
    credentials: dbt_profile
    schema: "{{ target_schema }}_AGENTS"
check:
  description_scope: public
  external_schemas: []
  measured_values:
    min_number: 10
    allow: []
    exempt: []
    count_nouns: []
  rules:
    config_missing: warning
    missing_model_description: warning
    missing_column_description: warning
    sampled_values_in_description: error
    measured_values_in_context: warning
    manifest_target_mismatch: error
    manifest_empty: error
    column_meta_missing: off
    column_meta_incomplete: off
    skill_without_uses: warning
    skill_unresolved_uses: error
```

The table below is generated from the JSON Schema shipped in the package. Do not edit
it by hand. Run `uv run python scripts/gen_config_reference.py` instead; `make verify`
fails when it is stale.

<!-- BEGIN CONFIG REFERENCE (generated by scripts/gen_config_reference.py) -->

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `version` | `1` | required | Config format version. Only 1 is valid. |
| `project` | string | manifest metadata.project_name, lowercased, - replaced by _ | Key that owns this project's rows. Pattern ^[a-z][a-z0-9_]{0,62}$. Must be unique within an agents schema. |
| `owner` | string | none | Free text, for example a team email. Published to DBT_PROJECT. |
| `description` | string | none | Free text. Published to DBT_PROJECT and the project/<project> ROOT row. |
| `include_packages` | boolean | `true` | Also publish models from installed dbt packages. |
| `exclude_packages` | list of string | `[]` | Package names never published, even when include_packages is true. |
| `column_meta` | `as_parsed` \| `inherit_model` | `"as_parsed"` | Column meta to publish. as_parsed: each column's own meta from the manifest. inherit_model: the model's meta merged under the column's own meta (column keys win). dbt-core and dbt Fusion 2.0+ do not copy model meta onto columns. |
| `skills_dir` | string | `"agents/skills"` | Directory of markdown skill files, relative to the project. A missing directory means no skills. |
| `semantic_layer` | mapping | none | dbt Semantic Layer definitions, read from semantic_manifest.json next to manifest.json (dbt parse writes both). |
| `semantic_layer.publish` | boolean | `true` | Publish semantic models, metrics and saved queries when semantic_manifest.json is present. |
| `semantic_layer.group_by` | boolean | `true` | Also publish DBT_METRIC_GROUP_BY: the group-by names valid for each metric. |
| `semantic_layer.host` | string | none | dbt platform host serving the Semantic Layer and the dbt MCP server, such as cloud.getdbt.com. Published so agents know where to run metrics. Not a secret. |
| `semantic_layer.environment_id` | ['integer', 'string'] | none | dbt platform deployment environment ID whose Semantic Layer serves these metrics (the MCP header x-dbt-prod-environment-id). Not a secret. |
| `environments` | mapping | prod (credentials: env, schema: AGENTS) and dev (credentials: dbt_profile, schema: "{{ target_schema }}_AGENTS") | Named publish targets. Names match ^[a-z][a-z0-9_]{0,30}$. |
| `environments.<name>.credentials` | `env` \| `dbt_profile` | required | env = WAREHOUSE_CREDENTIALS from the environment (CI); dbt_profile = the project's dbt profile (developers). |
| `environments.<name>.database` | string | from the credentials | Snowflake database, BigQuery project, Databricks catalog or DuckDB catalog. Template allowed. |
| `environments.<name>.schema` | string | required | Agents schema (BigQuery dataset). Template allowed: {{ target_schema }}, {{ target_database }} (dbt_profile only), {{ project }}, {{ env }}. |
| `environments.<name>.parse_target` | mapping | none | Production shape for `dbt parse` in CI: used by write-parse-profile --env and the manifest_target_mismatch rule. Plain strings, no templates. Does not change where the agents schema is written. |
| `environments.<name>.parse_target.type` | `snowflake` \| `bigquery` \| `databricks` \| `duckdb` | required | Warehouse type of the parse profile. |
| `environments.<name>.parse_target.name` | string | the environment name | Profile target name. |
| `environments.<name>.parse_target.database` | string | required except for duckdb | Snowflake database, BigQuery project or Databricks catalog. Required except for duckdb. |
| `environments.<name>.parse_target.schema` | string | required | dbt target schema (BigQuery dataset). |
| `environments.<name>.parse_target.location` | string | none | BigQuery dataset location. BigQuery only. |
| `check` | mapping | none | Settings for `dbt-agents-schema check` (also run by publish). |
| `check.description_scope` | `public` \| `all` | `"public"` | Models the description rules apply to: public = models with access: public; all = every published model. |
| `check.external_schemas` | list of string | `[]` | Schemas skills may reference in uses that dbt does not build. |
| `check.measured_values` | mapping | none | Settings for the measured_values_in_context rule. |
| `check.measured_values.min_number` | integer | `10` | Numbers below this are never flagged. |
| `check.measured_values.allow` | list of string | `[]` | Regular expressions; a line that matches one may contain numbers (count phrases are still flagged). |
| `check.measured_values.exempt` | list of string | `[]` | Regular expressions; a line that matches one may contain count phrases. |
| `check.measured_values.count_nouns` | list of string | `[]` | Extra regex nouns for count phrases, for example grants?. |
| `check.rules` | mapping | none | Severity per configurable rule. |
| `check.rules.config_missing` | `error` \| `warning` \| `off` | `"warning"` | No agents_schema.yml found. |
| `check.rules.missing_model_description` | `error` \| `warning` \| `off` | `"warning"` | A model in description_scope has an empty description. |
| `check.rules.missing_column_description` | `error` \| `warning` \| `off` | `"warning"` | A column of a model in description_scope has an empty description. |
| `check.rules.sampled_values_in_description` | `error` \| `warning` \| `off` | `"error"` | A description looks like data profiling output (min/max, null rates, sample values, row counts). |
| `check.rules.measured_values_in_context` | `error` \| `warning` \| `off` | `"warning"` | Published text (model and column descriptions and meta, skill files) contains a measured value such as a row count. |
| `check.rules.manifest_target_mismatch` | `error` \| `warning` \| `off` | `"error"` | With --env: a published model's database or schema differs from the environment's parse_target. |
| `check.rules.manifest_empty` | `error` \| `warning` \| `off` | `"error"` | The manifest has no published models. |
| `check.rules.column_meta_missing` | `error` \| `warning` \| `off` | `"off"` | No column of any published model has a non-empty meta (set error when every published column should carry meta). |
| `check.rules.column_meta_incomplete` | `error` \| `warning` \| `off` | `"off"` | A published model has a non-empty meta but some of its columns have none. One finding per model; set error when every column of such a model should carry meta. |
| `check.rules.skill_without_uses` | `error` \| `warning` \| `off` | `"warning"` | A skill file has no uses frontmatter. |
| `check.rules.skill_unresolved_uses` | `error` \| `warning` \| `off` | `"error"` | A uses.schemas or uses.tables entry matches no published model and is not in external_schemas. |
| `check.rules.semantic_manifest_missing` | `error` \| `warning` \| `off` | `"warning"` | manifest.json has semantic models or metrics but no semantic_manifest.json sits next to it, so no metrics are published. |
| `check.rules.semantic_manifest_mismatch` | `error` \| `warning` \| `off` | `"error"` | semantic_manifest.json and manifest.json come from different dbt parse runs: a semantic model reads another table than its dbt model. |
| `check.rules.missing_metric_description` | `error` \| `warning` \| `off` | `"warning"` | A published metric has an empty description. |

<!-- END CONFIG REFERENCE -->

**Templates.** `schema` and `database` accept `{{ target_schema }}`,
`{{ target_database }}`, `{{ project }}` and `{{ env }}`. Any other `{{ ... }}` is a
config error. `target_schema` and `target_database` come from your dbt profile, so they
only work with `credentials: dbt_profile`. On Snowflake, rendered values are uppercased.

**Credentials: `env`.** Reads `WAREHOUSE_CREDENTIALS`, a YAML or JSON mapping:

| Warehouse | Keys |
| --- | --- |
| Snowflake | `type: snowflake`, `account`, `user`, `warehouse`, `database`, optional `role`; one of `password`, `private_key_pem` (+ optional `private_key_passphrase`), `private_key_path` |
| BigQuery | `type: bigquery`, `project_id`, optional `location`; `credentials_json` (service-account mapping) or `auth_method: adc` |
| Databricks | `type: databricks`, `host`, `http_path`, `catalog`, `token` |
| DuckDB | `type: duckdb`, `path` |

`write-parse-profile` also needs the dbt target schema, so add `schema` (BigQuery:
`dataset`) to `WAREHOUSE_CREDENTIALS`, or provide `DBT_PROFILES_YML` instead. Publish
ignores this key.

**Credentials: `dbt_profile`.** Reads the profile named in `dbt_project.yml` from
`profiles.yml`. The file is found through `--profiles-dir`, then `DBT_PROFILES_DIR`, then
the project directory, then `~/.dbt/`. The target is `--target`, else the profile's
default. Inside `profiles.yml` only `{{ env_var('NAME') }}` and
`{{ env_var('NAME', 'default') }}` are supported. Supported adapters: snowflake
(password, key pair, `authenticator: externalbrowser`), bigquery (`oauth`,
`service-account`, `service-account-json`), databricks (token) and duckdb.

**Skills.** Every `*.md` file under `skills_dir` is published as
`skill/<project>/<path>`. Front matter declares what the skill reads, and `check`
verifies it:

```markdown
---
uses:
  schemas: [FINANCE_MARTS]
  tables: [FINANCE_MARTS.FCT_REVENUE]
---
# Revenue skill
```

## CLI reference

These options work with every command: `--project-dir` (default `.`), `--config`
(default `<project-dir>/agents_schema.yml`), `--manifest` (default
`<project-dir>/target/manifest.json`), `--semantic-manifest` (default
`semantic_manifest.json` next to the manifest, or `<name>.semantic_manifest.json` next to
a manifest saved as `<name>.json`). `dbt-agents-schema --version` prints the version.

| Command | Options | What it does |
| --- | --- | --- |
| `dbt-agents-schema check` | `--env`, `--parse`, `--format text\|json\|github\|gitlab`, `--output` | Validates config, manifest and skills. Needs no warehouse. `--env NAME` also runs the environment-dependent rule `manifest_target_mismatch` against that environment's `parse_target` (an undefined environment exits 2). `--parse` runs `dbt parse` first. `github` prints PR annotations; `gitlab` writes a Code Quality report to `--output` (default `gl-code-quality-report.json`) and prints text. |
| `dbt-agents-schema publish` | `--env`, `--target`, `--profiles-dir`, `--dry-run`, `--force-takeover` | Checks (including `manifest_target_mismatch` for `--env`), plans and replaces this project's rows in the agents schema for environment `--env`. `--dry-run` prints the plan and target schema without connecting. `--force-takeover` overrides the ownership guard (exit 4). |
| `dbt-agents-schema unpublish` | `--env`, `--target`, `--profiles-dir`, `--project`, `--yes` | Deletes one project's rows, including its `ROOT` rows. `--project` defaults to this project's key. Without `--yes` it asks for confirmation, and refuses when stdin is not a terminal. |
| `dbt-agents-schema init` | `--ci github\|gitlab\|none`, `--force` | Writes starter files (see [Install](#install)). |
| `dbt-agents-schema fetch-manifest` | `--account-id`, `--job-id`, `--host`, `--out`, `--with-semantic-manifest` | Downloads the latest `manifest.json` of a dbt platform job (see [dbt platform projects](#dbt-platform-projects)). `--with-semantic-manifest` also downloads that job's `semantic_manifest.json` next to it. |
| `dbt-agents-schema write-parse-profile` | `--out`, `--env` | Writes `<out>/profiles.yml` (mode 0600) so CI can run `dbt parse`. With `--env NAME` and a `parse_target` on that environment, the profile is built from `parse_target` with placeholder credentials, and `WAREHOUSE_CREDENTIALS` is not read (see [Production parse target](#production-parse-target)). Otherwise it is built from `WAREHOUSE_CREDENTIALS`. Either way the file holds no secrets. Never overwrites an existing file. |

`--target` and `--profiles-dir` only apply to environments with
`credentials: dbt_profile`.

## Production parse target

`dbt parse` writes each model's database and schema into the manifest, and publish
copies them into `DBT_MODEL`. Agents use those names to query the models. If CI parses
against a dev or CI target, the agents schema points agents at the wrong tables. Add a
`parse_target` to the environment you publish:

```yaml
environments:
  prod:
    credentials: env
    schema: AGENTS
    parse_target:
      type: snowflake        # snowflake | bigquery | databricks | duckdb
      database: ANALYTICS    # Snowflake database, BigQuery project, Databricks catalog
      schema: FINANCE        # the dbt target schema (BigQuery dataset) of production
      # name: prod           # profile target name; default: the environment name
      # location: US         # BigQuery only
```

`parse_target` takes plain strings (no templates) and does not change where the agents
schema is written. It does two things:

- `dbt-agents-schema write-parse-profile --env prod --out DIR` writes a profile with
  these names and placeholder credentials. `dbt parse` never connects, so no real
  credential is needed, and `WAREHOUSE_CREDENTIALS` is not read. Both CI wrappers use
  this when `DBT_PROFILES_YML` is not set. Keep the target name (`name`) equal to the one
  your project's `target.name` logic expects in production.
- `check --env prod` and `publish --env prod` report `manifest_target_mismatch` (error)
  for every published model whose database differs from `parse_target.database`, or
  whose schema does not start with `parse_target.schema`. Both comparisons ignore case,
  and the database comparison is skipped when `database` is unset (DuckDB). A mismatch
  stops publish before it connects.

Two related rules check the manifest itself: `manifest_empty` (error) when no model
would be published, and `column_meta_missing` (`off` by default) when no column carries
`meta` at all.

dbt-core and dbt Fusion 2.0+ do not copy a model's `meta` onto its columns (early Fusion
previews did). If your agents rely on column `meta`, either set `meta` on each column in
the properties YAML, or set `column_meta: inherit_model` to publish each column with the
model's `meta` merged under its own (column keys win). Then set
`column_meta_incomplete: error`, which reports every model with `meta` whose columns do
not all carry it, so a column added without `meta` fails the check.

## Keep measurements out of published context

Descriptions, `meta` and skills are published for agents to read. A number written into
them, such as "holds 94 rows", "3 of 7 connectors" or "about 2M events a day", goes
stale, and an agent quotes it as current instead of running a query. The
`measured_values_in_context` rule (warning by default) flags such lines.

Describe the method instead: say what the model counts and which query gives the
current value.

It scans the description and `meta` of each published model and column (`meta` as JSON
with sorted keys) and every line of every skill file. Each line is stripped of
surrounding whitespace and one leading list marker (`10. `, `3) `), then checked in
order:

1. **Count phrases** are flagged unless the line matches an `exempt` pattern: a number
   followed by a count noun (`rows`, `records`, `tables`, `columns`, `events`, `jobs`,
   `users`, `customers`, `accounts`, `orders`, `transactions`, plus your
   `count_nouns`), `N of M`, a multiplier (`2x`, `1.5x`) or a `K`/`M`/`B` suffix (`40K`,
   `3M`; uppercase only). `1 row per` and `1 record per` are always exempt.
2. **Allowed lines** are skipped: lines that match a built-in pattern (`>=`/`<=` with a
   number, `0-100`, `one row per`, `1:1`, `accepted values`, `percentile`, `p95`-style
   names, and standard identifiers such as `ISO 4217`, `ISO-8601`, `RFC 3339`,
   `IEC 80000` or `IEEE 754`) or one of your `allow` patterns.
3. **Any other number** at or above `min_number` (default 10) is flagged.

A count phrase is flagged even on an allowed line, so "p95 latency (94 rows)" is still
reported. At most one finding is reported per line. Model and column findings name the
node; skill findings give the file and line.

Configure it under `check.measured_values`. Every pattern is a Python regular
expression, matched case-insensitively. An invalid one is `config_invalid`, naming the
key and index.

```yaml
check:
  measured_values:
    min_number: 10                 # numbers below this are never flagged
    allow:                         # a matching line may contain numbers
      - '\bHTTP \d{3}\b'           # "returns HTTP 429 when rate limited"
    exempt:                        # a matching line may contain count phrases
      - 'sync_frequency'           # "stale when older than 2x the sync_frequency"
    count_nouns:                   # extra nouns for count phrases
      - 'grants?'
      - 'syncs?'
  rules:
    measured_values_in_context: warning   # error to block, off to disable
```

| Line | Result |
| --- | --- |
| `Holds 94 rows.` | flagged (count phrase) |
| `One row per order.` / `1 row per order.` | not flagged |
| `10. Never name a model in prose.` | not flagged (list marker) |
| `Retry after 30 seconds.` | flagged (number ≥ 10) unless an `allow` pattern matches |
| `Stale when older than 2x the sync_frequency.` | flagged unless an `exempt` pattern matches |
| `Keep 3 decimals.` | not flagged (below `min_number`) |

`sampled_values_in_description` is a separate rule for profiling output in
descriptions. Both may report the same line.

## GitHub setup

dbt Fusion is now the default engine. The reusable workflow installs dbt Fusion with the
official installer at `dbt-fusion-version`, which defaults to the installer's `stable`
channel; set an exact version such as `2.0.14` to pin it. Set `dbt-engine: core` to keep
dbt-core, as in 0.1.

Create the agents schema and the publishing identity first (steps 2 to 5 of
[Set up a project, step by step](#set-up-a-project-step-by-step)). Then:

1. Add `parse_target` to the environment you publish (see
   [Production parse target](#production-parse-target)). The workflow then writes a
   placeholder profile, and no profile secret is needed.
2. Add the repository secret `WAREHOUSE_CREDENTIALS` (Settings > Secrets and variables >
   Actions). Only the publish steps receive it. If you cannot use `parse_target`, add
   `DBT_PROFILES_YML` with the `profiles.yml` that `dbt parse` should use.
3. Copy `examples/github/agents-schema.yml` to `.github/workflows/agents-schema.yml`
   (`init --ci github` does this for you):

```yaml
on:
  workflow_dispatch:
  pull_request:
    paths: ["models/**", "macros/**", "agents/skills/**", "dbt_project.yml",
            "packages.yml", "package-lock.yml", "agents_schema.yml",
            ".github/workflows/agents-schema.yml"]
  push:
    branches: [main]
    paths: [...]                     # the same list
concurrency:
  group: ${{ github.event_name == 'pull_request' && format('agents-schema-pr-{0}', github.ref) || 'agents-schema-publish' }}
  cancel-in-progress: ${{ github.event_name == 'pull_request' }}
jobs:
  agents-schema:
    uses: DavidHrncir/dbt-agents-schema/.github/workflows/dbt-agents-schema.yml@v0.4.1
    with:
      mode: ${{ github.event_name == 'pull_request' && 'check' || 'publish' }}
      environment: prod
      warehouse: snowflake
      package-version: "0.4.1"
    secrets:
      WAREHOUSE_CREDENTIALS: ${{ secrets.WAREHOUSE_CREDENTIALS }}
```

One job checks pull requests (findings show up as annotations) and publishes on push to
`main` or a manual run. Checks of the same pull request cancel each other. Publishes
share one queue and are never cancelled, so two never overlap.

The workflow runs, in order: validate inputs, checkout, set up Python, install the dbt
engine and the package, write the profile (`DBT_PROFILES_YML` when set, else
`write-parse-profile --env <environment>`), `dbt deps`, `dbt parse --no-partial-parse`,
then `check --env <environment> --format github` (check mode), or
`publish --env <environment> --dry-run` followed by `publish --env <environment>`
(publish mode).

| Input | Default | Meaning |
| --- | --- | --- |
| `mode` | required | `check` or `publish`. |
| `environment` | `prod` | Environment from `agents_schema.yml`. |
| `warehouse` | required unless `dbt-adapter` is set | `snowflake`, `bigquery`, `databricks` or `duckdb`. Selects the package extra and, with dbt-core, the adapter. |
| `dbt-engine` | `fusion` | `fusion` or `core`. |
| `dbt-fusion-version` | see CHANGELOG | dbt Fusion version (engine `fusion`). |
| `dbt-version` | `>=1.8,<2` | dbt-core specifier (engine `core`). |
| `dbt-adapter` | `dbt-<warehouse>` | Adapter package (engine `core`). A 0.1 caller that sets only `dbt-adapter` keeps working: the warehouse is derived from it. |
| `package-version` | required unless `package-spec` is set | Exact dbt-agents-schema version. |
| `package-spec` | none | A full pip requirement, such as a git URL pinned to a commit. Replaces `package-version`. A bare URL gets the warehouse extra added. |
| `parse-env` | none | `KEY=VALUE` lines exported to every later step, for `env_var()` calls at parse time. Blank and `#` lines are ignored. Keys must match `^[A-Z_][A-Z0-9_]*$` and cannot be `WAREHOUSE_CREDENTIALS`, `DBT_PROFILES_YML`, `DBT_PROFILES_DIR`, `PACKAGE_REPO_TOKEN` or start with `GITHUB_`/`RUNNER_`. Values are not masked, so never put secrets here. |
| `project-dir` | `.` | dbt project directory. |
| `python-version` | `3.12` | Python version. |

Secrets: `WAREHOUSE_CREDENTIALS` (required for publish; only the publish steps receive
it), `DBT_PROFILES_YML` (optional; only the profile step), `PACKAGE_REPO_TOKEN`
(optional read-only token for installing `package-spec` from a private repository; only
the install step, through a git `insteadOf` rule that the step removes again, never
written inside the checkout).

A reusable workflow does not see the caller's `env:`, so variables that `env_var()`
needs during `dbt parse` go in `parse-env`:

```yaml
    with:
      parse-env: |
        DBT_ENV_NAME=prod
        SOURCE_DATABASE=RAW
```

To install an unreleased commit from a private fork:

```yaml
    with:
      package-spec: git+https://github.com/acme/dbt-agents-schema@0123abcd
    secrets:
      PACKAGE_REPO_TOKEN: ${{ secrets.PACKAGE_REPO_TOKEN }}
```

If the dbt project lives in a subdirectory, set `project-dir` and adjust `paths`. For a
monorepo with several dbt projects, add one job per project, each with its own
`project-dir` and its own concurrency group.

**Upgrading a 0.1 caller.** A 0.1 caller (`dbt-adapter`, `package-version`) still
works, but it now parses with dbt Fusion; set `dbt-engine: core` to keep dbt-core.
`WAREHOUSE_CREDENTIALS` no longer reaches the profile step. Add `parse_target`, or pass
`DBT_PROFILES_YML`, otherwise the profile step fails with exactly that message.

## GitLab setup

Create the agents schema and the publishing identity first (steps 2 to 5 of
[Set up a project, step by step](#set-up-a-project-step-by-step)). Then:

1. Add `parse_target` to the environment you publish (see
   [Production parse target](#production-parse-target)), so merge request checks need
   no profile variable.
2. Add the CI/CD variable `WAREHOUSE_CREDENTIALS` (Settings > CI/CD > Variables). Make
   it type **File** and **protected**, so only default-branch pipelines receive it.
   GitLab cannot mask a multi-line JSON or YAML document, so don't rely on masking. If
   you cannot use `parse_target`, set an unprotected `DBT_PROFILES_YML` with the output
   of `dbt-agents-schema write-parse-profile`, which holds no secrets.
3. Include the template from your `.gitlab-ci.yml` (see `examples/gitlab/.gitlab-ci.yml`;
   `init --ci gitlab` writes it):

```yaml
include:
  - remote: https://raw.githubusercontent.com/DavidHrncir/dbt-agents-schema/v0.4.1/templates/gitlab/dbt-agents-schema.yml
    inputs:
      package_version: "0.4.1"
      warehouse: snowflake
      environment: prod
      # dbt_engine: core
```

You can also use `include: project:` with `ref: v0.4.1` and
`file: templates/gitlab/dbt-agents-schema.yml`, or copy the template into your repository
and use `include: local:`. The template does not use the GitLab CI/CD Catalog.

Inputs have the same meaning and defaults as on GitHub, in snake_case: `project_dir`,
`python_version`, `mode` (`auto` (default), `check` or `publish`), `environment`,
`warehouse`, `dbt_engine` (default `fusion`), `dbt_fusion_version`, `dbt_version`,
`dbt_adapter`, `package_version`, `package_spec`. There is no `parse_env`: included jobs
already see the project's CI/CD variables, so define the variables your `env_var()`
calls need there. `WAREHOUSE_CREDENTIALS` and `DBT_PROFILES_YML` are unset before
`dbt deps` and `dbt parse --no-partial-parse` run.

With `mode: auto` there are two jobs. `dbt-agents-schema-check` runs
`check --env <environment>` on merge request pipelines, and its findings appear in the
Code Quality widget. `dbt-agents-schema-publish` runs on the default branch: a dry run,
then the publish. `resource_group: dbt-agents-schema-$CI_PROJECT_PATH` makes sure only
one publish runs at a time.

**Pre-commit.** To run `check --parse` locally before each commit:

```yaml
repos:
  - repo: https://github.com/DavidHrncir/dbt-agents-schema
    rev: v0.4.1
    hooks:
      - id: dbt-agents-schema-check
        additional_dependencies: ["dbt-core>=1.8,<2", "dbt-snowflake"]
```

## Developer workflow

Developers publish to their own schema with the `dev` environment. It uses their
existing dbt profile, so they need no new secret:

```bash
dbt parse
dbt-agents-schema check
dbt-agents-schema publish --env dev --dry-run      # see what would be written, no connection
dbt-agents-schema publish --env dev                # writes to <your target schema>_AGENTS
dbt-agents-schema publish --env dev --target ci --profiles-dir ./profiles
dbt-agents-schema unpublish --env dev --yes        # clean up
```

The default `dev` schema is `{{ target_schema }}_AGENTS`. Each developer gets their own
agents schema, and `prod` is never touched. The first `publish --env dev` creates that
schema when it does not exist, which needs your profile's identity to be allowed to
create schemas, as dbt developers usually are. If it is not, have the schema created for
you first. To point an agent at your dev schema, give it the `ROOT` table in that schema.

## dbt platform projects

If dbt platform builds your project, download its manifest instead of running
`dbt parse`:

```bash
export DBT_CLOUD_API_TOKEN=...            # service token with job read access
dbt-agents-schema fetch-manifest --account-id 12345 --job-id 67890
dbt-agents-schema publish --env prod
```

`fetch-manifest` calls the Administrative API v2 endpoint
`/api/v2/accounts/<account_id>/jobs/<job_id>/artifacts/manifest.json`. It gets the
manifest from the latest run of that job. `--host` defaults to `cloud.getdbt.com`. For
other regions or cells, pass your access URL host, for example
`--host ab123.us1.dbt.com`. `--out` defaults to `<project-dir>/target/manifest.json`,
where `check` and `publish` look for it. If the download fails, any existing manifest is
kept. The token is never logged and is not sent along when a redirect points to another
host.

Choose a job that runs on your production environment and generates docs or runs
`dbt build`, so the manifest matches what is deployed.

Add `--with-semantic-manifest` to download the job's `semantic_manifest.json` as well
(from `/artifacts/semantic_manifest.json`). This is the file the dbt platform deploys to
the Semantic Layer, so the metrics published to the agents schema are exactly the ones
the Semantic Layer serves, rather than what was on `main` at merge time.

## dbt Semantic Layer

`dbt parse` writes `target/semantic_manifest.json` next to `manifest.json`. When it is
there (and `semantic_layer.publish` is not `false`), every publish also writes the
project's semantic models, entities, dimensions, metrics and saved queries, plus
`DBT_METRIC_GROUP_BY`: for each metric, every name an agent can pass as a `group_by`
(for example `plant__plant_name` or `metric_time`). CI needs no extra step: the workflow
already runs `dbt parse`, and parsing reads no warehouse data. Both the newer semantic
layer YAML (simple metrics with `agg` and `expr`) and the older one (metrics that point
at measures) are read.

The agents schema describes metrics; it does not run them. MetricFlow compiles each
request to SQL at query time, so a governed number comes from the dbt Semantic Layer.
The ROOT row `semantic_layer` and the built-in analyst skill tell agents to:

1. find the metric in `DBT_METRIC` and its valid group-by names in `DBT_METRIC_GROUP_BY`
   (one SQL query, instead of `list_metrics` and `get_dimensions` calls);
2. check `DBT_SAVED_QUERY` for a curated request;
3. run it with the dbt MCP server tool `query_metrics` (or `get_metrics_compiled_sql`)
   against the environment in `DBT_PROJECT.semantic_layer_environment_id`;
4. fall back to SQL on `DBT_MODEL` only when no metric fits, and say so.

Set `semantic_layer.host` and `semantic_layer.environment_id` so agents know which dbt
platform deployment serves the metrics. Neither is a secret; the agent still needs its
own token for the dbt MCP server.

```yaml
semantic_layer:
  host: cloud.getdbt.com       # dbt platform access URL host
  environment_id: 123456       # deployment environment that serves the Semantic Layer
```

Timing: CI publishes at merge, while the dbt platform updates the Semantic Layer when its
production job runs. Until that job runs, a new or changed metric can be in the agents
schema before the Semantic Layer serves it. To avoid that gap, publish from the job's
artifacts: `fetch-manifest --with-semantic-manifest`, then `publish`.

`DBT_METRIC_GROUP_BY` is derived from the semantic manifest with MetricFlow's join rules
(dimensions of the metric's own semantic model through its primary entity, one join to a
model that holds the entity as primary, unique or natural, and one more join from
there). If the Semantic Layer rejects a name, the MCP tool `get_dimensions` is the
authority. Set `semantic_layer.group_by: false` to skip the table.

Check rules: `semantic_manifest_missing` (warning) when the manifest defines metrics but
no semantic manifest is found; `semantic_manifest_mismatch` (error) when the two files
come from different `dbt parse` runs, so a semantic model would point at another table
than its dbt model (for example a semantic manifest left over from a dev parse); and
`missing_metric_description` (warning).

## What gets published

Twelve tables in the agents schema: six for models, lineage and skills, and six for the
dbt Semantic Layer (empty for a project without one). Table names are uppercase. Column names are lowercase,
except on Snowflake, where both are stored uppercase so unquoted SQL such as
`SELECT project FROM DBT_MODEL` works on every warehouse. `json` columns are `VARIANT`
on Snowflake, `JSON` on BigQuery and DuckDB, and JSON text in a `STRING` on Databricks.

Every table except `ROOT` has a `project` column, and a publish replaces only the rows
for its own `project`. Filter on it to scope a query to one project, or leave it out to
search all of them.

**`DBT_PROJECT`**: one row per published project.

| Column | Contents |
| --- | --- |
| `project` | The `project` key from `agents_schema.yml` (primary key) |
| `dbt_project_name` | `name` from `dbt_project.yml` |
| `owner`, `description` | From `agents_schema.yml` |
| `environment` | The environment used for this publish, for example `prod` |
| `repo_url`, `git_sha`, `git_branch` | Where the publish came from; `repo_url` drives the ownership guard (exit 4) |
| `dbt_version`, `manifest_generated_at` | From the manifest |
| `publisher_version`, `spec_version` | The dbt-agents-schema version and table layout version (`2`) |
| `published_at` | UTC time of the publish |
| `model_count`, `column_count`, `dependency_count`, `skill_count` | Rows written |
| `semantic_model_count`, `metric_count`, `saved_query_count` | Semantic Layer rows written |
| `semantic_layer_host`, `semantic_layer_environment_id` | From `semantic_layer` in `agents_schema.yml`: where agents run this project's metrics (null when not set) |

**`DBT_MODEL`**: one row per published model. Key: `project`, `unique_id`.

| Column | Contents |
| --- | --- |
| `unique_id`, `name`, `package_name` | dbt identifiers, for example `model.finance.fct_revenue` |
| `database_name`, `schema_name`, `alias`, `relation_name` | Where the model is built; `relation_name` is the fully qualified name to query (null for ephemeral models) |
| `materialization`, `access` | `table`, `view`, `incremental`, ...; `public`, `protected` or `private` |
| `description` | Model description (empty string when missing) |
| `file_path` | Path of the model's SQL file in the dbt project |
| `tags`, `meta` | `json`: the tag array and the model's `meta` |

**`DBT_COLUMN`**: one row per documented column. Key: `project`, `model_id`,
`column_name`.

| Column | Contents |
| --- | --- |
| `model_id` | The parent model's `unique_id` |
| `column_name`, `data_type`, `description` | From the model's YAML (`data_type` and `description` are empty strings when missing) |
| `meta` | `json`: the column's `meta`; with `column_meta: inherit_model`, the model's `meta` merged under it |

**`DBT_DEPENDENCY`**: one row per lineage edge into a published model. Key: `project`,
`upstream_id`, `downstream_id`.

| Column | Contents |
| --- | --- |
| `upstream_id`, `downstream_id` | `unique_id`s; the downstream side is always a published model |
| `upstream_type`, `downstream_type` | `model`, `source`, `seed`, `snapshot`, ...; `downstream_type` is always `model` |
| `upstream_project` | This project when the upstream node is in the same manifest, else null |

**`SKILL_USE`**: which models and schemas each skill uses (from the skill's `uses`
front matter). Key: `project`, `skill_key`, `use_kind`, `object_ref`.

| Column | Contents |
| --- | --- |
| `skill_key` | The skill's `ROOT` key, for example `skill/finance/revenue_overview` |
| `use_kind`, `object_ref` | `table` or `schema`, and the reference as written in `uses` (for example `FINANCE_MARTS.FCT_PAYMENTS` or `finance_marts`) |
| `provider` | Always `dbt` |

**`DBT_SEMANTIC_MODEL`**: one row per semantic model. Key: `project`, `name`.

| Column | Contents |
| --- | --- |
| `name`, `unique_id`, `label`, `description` | From the semantic model |
| `model_id` | `unique_id` of the dbt model it reads (joins to `DBT_MODEL`) |
| `relation_name`, `database_name`, `schema_name`, `alias` | The table MetricFlow reads |
| `primary_entity`, `agg_time_dimension` | The entity that prefixes its dimensions, and its default time dimension |
| `meta` | `json` |

**`DBT_SEMANTIC_ENTITY`**: one row per entity (join key). Key: `project`,
`semantic_model`, `name`. Columns: `entity_type` (`primary`, `unique`, `natural` or
`foreign`), `expr`, `label`, `description`.

**`DBT_SEMANTIC_DIMENSION`**: one row per dimension. Key: `project`, `semantic_model`,
`name`. Columns: `qualified_name` (`<primary entity>__<dimension>`), `dimension_type`
(`categorical` or `time`), `expr`, `time_granularity` (finest grain of a time
dimension), `label`, `description`.

**`DBT_METRIC`**: one row per metric. Key: `project`, `name`.

| Column | Contents |
| --- | --- |
| `name`, `unique_id`, `label`, `description` | From the metric |
| `metric_type` | `simple`, `ratio`, `derived`, `cumulative` or `conversion` |
| `semantic_model`, `agg`, `expr`, `agg_time_dimension` | Where and how a simple (or cumulative, conversion) metric aggregates |
| `metric_filter` | The metric's own `where` filter, as Jinja (`{{ Dimension('...') }} = ...`) |
| `input_metrics` | `json` array: the numerator and denominator of a ratio, or the inputs of a derived metric |
| `type_params`, `meta` | `json`: the full definition, and `meta` |

**`DBT_METRIC_GROUP_BY`**: the names valid in `group_by` and `where` for each metric.
Key: `project`, `metric_name`, `group_by`.

| Column | Contents |
| --- | --- |
| `group_by` | The name to pass, for example `metric_time`, `plant__plant_name`, `inventory_position__material__material_group` or an entity such as `customer` |
| `group_by_type` | `time_dimension`, `dimension` or `entity` |
| `semantic_model`, `dimension_name` | Where the value comes from |
| `entity_path` | `json` array: the join path |
| `time_granularity`, `description` | Finest grain of a time dimension; the dimension's description |

**`DBT_SAVED_QUERY`**: one row per saved query. Key: `project`, `name`. Columns:
`label`, `description`, `metrics`, `group_by`, `where_filters`, `order_by`, `exports`
(`json` arrays) and `query_limit`.

**`ROOT`**: text documents for agents, keyed by `provider` (always `dbt` for this tool)
and `key`; the text is in `content`.

| `key` | Content |
| --- | --- |
| `overview`, `project`, `model`, `column`, `dependency`, `skill_use`, `semantic_model`, `semantic_entity`, `semantic_dimension`, `metric`, `metric_group_by`, `saved_query` | A description of each table, shared by every project |
| `semantic_layer` | How to answer metric questions: find the metric and its group-by names here, then run it through the dbt Semantic Layer |
| `skill/dbt-agents-schema-analyst` | The built-in analyst skill for your warehouse's SQL dialect |
| `project/<project>` | A markdown overview of one project, with an example query |
| `skill/<project>/<path>` | One per skill file, `<path>` being its path under `skills_dir` without `.md` |

Only models are published: those in the root project, plus models from installed
packages when `include_packages` is true. Seeds, sources and snapshots appear only as
upstream nodes in `DBT_DEPENDENCY`.

Example queries:

```sql
-- Which projects are published, and when?
SELECT project, owner, environment, published_at, model_count
FROM DBT_PROJECT ORDER BY project;

-- Find revenue models across every project
SELECT project, name, relation_name, description
FROM DBT_MODEL
WHERE LOWER(name) LIKE '%revenue%' OR LOWER(description) LIKE '%revenue%';

-- What feeds a model?
SELECT upstream_id, upstream_type
FROM DBT_DEPENDENCY
WHERE project = 'finance' AND downstream_id = 'model.finance.fct_revenue';

-- Read a skill
SELECT content FROM ROOT WHERE provider = 'dbt' AND key = 'skill/finance/revenue_overview';

-- Which governed metric answers "revenue per month by customer tier"?
SELECT m.name, m.metric_type, m.description, g.group_by
FROM DBT_METRIC m
JOIN DBT_METRIC_GROUP_BY g ON g.project = m.project AND g.metric_name = m.name
WHERE m.project = 'finance' AND m.name = 'revenue_usd'
  AND g.group_by IN ('metric_time', 'customer__tier');
```

## Warehouse permissions

The publishing identity creates and alters the twelve tables in the agents schema, and
deletes and inserts rows. It needs no access to your dbt models or sources: publish
reads only the manifest and the skill files.

**Create the schema yourself, then grant the publisher access to that schema only.** The
publisher looks the schema up first and runs `CREATE SCHEMA` only when it is missing, so
with an existing schema it needs no right to create schemas. That keeps a CI credential
from creating schemas anywhere else. If you would rather let the publisher create the
schema, add the optional grant shown for each warehouse.

Share one agents schema between projects with **one publishing identity**. The first
publish creates the tables, and that identity owns them. On Snowflake and Databricks,
adding columns (which a spec upgrade does) needs ownership of the tables, so a second
identity can write rows but cannot migrate them.

**Snowflake** (role in `WAREHOUSE_CREDENTIALS` or the profile):

```sql
-- As an administrator: the schema, and the publisher's access to it
CREATE SCHEMA IF NOT EXISTS <db>.AGENTS;
GRANT USAGE ON WAREHOUSE <wh> TO ROLE <publisher>;
GRANT USAGE ON DATABASE <db> TO ROLE <publisher>;
GRANT USAGE, CREATE TABLE ON SCHEMA <db>.AGENTS TO ROLE <publisher>;
GRANT SELECT, INSERT, DELETE ON ALL TABLES IN SCHEMA <db>.AGENTS TO ROLE <publisher>;
GRANT SELECT, INSERT, DELETE ON FUTURE TABLES IN SCHEMA <db>.AGENTS TO ROLE <publisher>;

-- Optional, only to let the publisher create the schema itself
GRANT CREATE SCHEMA ON DATABASE <db> TO ROLE <publisher>;
```

`ALTER TABLE ... ADD COLUMN` requires ownership of the table. Tables the publisher
creates are owned by its role. When migrating tables another role created (for example
the dbt Labs tool), publish once with the role that owns them, or transfer ownership
first.

**BigQuery** (service account or ADC identity):

```bash
# As an administrator: the dataset, then two grants
bq mk --dataset --location=US <project>:AGENTS
gcloud projects add-iam-policy-binding <project> \
  --member serviceAccount:<publisher>@<project>.iam.gserviceaccount.com \
  --role roles/bigquery.jobUser
```

Then give the service account **BigQuery Data Editor** (or Data Owner) on the `AGENTS`
dataset only, in the console (dataset > Sharing > Permissions) or with
`bq update --source` on the dataset's access list. Data Editor covers creating, altering
and dropping tables in the dataset, including the short-lived staging tables used for
large tables.

- `roles/bigquery.jobUser` on the project runs the queries and load jobs; it grants no
  data access.
- Grant no project-level data roles. `roles/bigquery.user` and `roles/bigquery.admin`
  include `bigquery.datasets.create` and access to every dataset in the project.
- Optional, only to let the publisher create the dataset itself:
  `bigquery.datasets.create` on the project.

**Databricks** (Unity Catalog; the principal that owns the token):

```sql
-- As an administrator: the schema, and the publisher's access to it
CREATE SCHEMA IF NOT EXISTS <catalog>.agents;
GRANT USE CATALOG ON CATALOG <catalog> TO `<publisher>`;
GRANT USE SCHEMA, CREATE TABLE ON SCHEMA <catalog>.agents TO `<publisher>`;
GRANT SELECT, MODIFY ON SCHEMA <catalog>.agents TO `<publisher>`;

-- Optional, only to let the publisher create the schema itself
GRANT CREATE SCHEMA ON CATALOG <catalog> TO `<publisher>`;
```

Unity Catalog is required (the grants, `information_schema` and `REPLACE WHERE` assume
it). The SQL warehouse also needs `CAN USE`. Publish stages rows in tables named
`_DBT_AGENTS_SCHEMA_STAGE_*` in the agents schema and drops them afterwards, also on
failure. If the process is killed mid-publish, drop any leftover
`_DBT_AGENTS_SCHEMA_STAGE_*` tables by hand. Adding columns to migrated tables requires
ownership (or `MANAGE`) of those tables.

**DuckDB:** write access to the database file. The publisher creates the schema.

**Read access for agents.** Agents only read the agents schema:

```sql
-- Snowflake
GRANT USAGE ON DATABASE <db> TO ROLE <agent>;
GRANT USAGE ON SCHEMA <db>.AGENTS TO ROLE <agent>;
GRANT SELECT ON ALL TABLES IN SCHEMA <db>.AGENTS TO ROLE <agent>;
GRANT SELECT ON FUTURE TABLES IN SCHEMA <db>.AGENTS TO ROLE <agent>;
-- Databricks
GRANT USE CATALOG ON CATALOG <catalog> TO `<agent>`;
GRANT USE SCHEMA, SELECT ON SCHEMA <catalog>.agents TO `<agent>`;
```

On BigQuery, give the agent's identity **BigQuery Data Viewer** on the dataset, plus
`roles/bigquery.jobUser` on the project it runs queries in. To answer questions from the
data itself, agents also need read access to the models listed in `DBT_MODEL`.

## Troubleshooting

Every error names the file, key or object involved and how to fix it. Look up the exit
code below.

### Exit 0 — success

Publish prints rows written per table, legacy rows removed, the target schema and the
elapsed time. `check` may still print warnings and info lines.

### Exit 1 — check errors

`check` or `publish` found at least one error-severity finding. Publish stops before it
connects. Common causes:

- `sampled_values_in_description`: a description contains profiling output (for example
  `min: 0`, `12% null`, `1,000 rows`). Rewrite it as prose, or set the rule to `warning`.
- `manifest_target_mismatch`: the manifest was parsed against another target than the
  environment's `parse_target`. Parse with the profile from
  `write-parse-profile --env <environment>`, or fix `parse_target`.
- `manifest_empty`: the manifest has no model to publish. Check that `dbt parse` ran in
  the right project.
- `skill_unresolved_uses`: a skill's `uses` names a schema or table that no published
  model has. Fix the name, or list the schema in `check.external_schemas`.
- `skill_key_duplicate`, `skill_frontmatter_invalid`, `config_invalid`,
  `project_key_invalid`: fix the named file. These cannot be turned off. (`publish`
  reports an invalid or unparseable `agents_schema.yml` with exit 2, not 1.)

Run `dbt-agents-schema check --format json` for machine-readable output.

### Exit 2 — config, manifest or credential error

- Invalid `agents_schema.yml` (publish and unpublish), or an `unpublish --project` key
  that does not match the project pattern.
- `manifest_missing`: run `dbt parse` (or `fetch-manifest`) first, or pass `--manifest`.
- Unknown environment: `--env` must name an entry under `environments`.
- `WAREHOUSE_CREDENTIALS` not set, not a mapping, or missing a key. The message names
  the key.
- `target_schema` used with `credentials: env`. Use `dbt_profile`, or write the schema
  out in full.
- Missing extra: install `dbt-agents-schema[<warehouse>]`.
- The schema holds `DBT_PROJECT` rows with a newer `spec_version` than this tool.
  Another project sharing the schema has upgraded. Upgrade dbt-agents-schema here too
  (in CI, the `uses:` ref and `package-version` or `package-spec`).
- `fetch-manifest`: `DBT_CLOUD_API_TOKEN` missing or rejected (401/403), or the job or
  run was not found (404).

### Exit 3 — warehouse or remote error

The warehouse rejected a statement or the connection failed. On Snowflake, BigQuery and
DuckDB no project rows were changed, though a new schema, table or column may already
have been created. On Databricks, tables replaced before the failure hold the new rows;
publish again once the cause is fixed. Check the
[permissions](#warehouse-permissions), the network, and that the warehouse is running.

- **"schema ... does not exist or is not visible ... and could not be created"** (BigQuery:
  "dataset ... does not exist and could not be created"): the agents schema is missing,
  or the publishing identity has no privilege on it, so the lookup cannot see it. Create
  the schema and apply the grants in [Warehouse permissions](#warehouse-permissions).
  Also check the name and database in `agents_schema.yml`, including case.
- **Permission denied on `ALTER TABLE`** (Snowflake, Databricks): another identity owns
  the tables. Publish with the owning identity, or transfer ownership (see
  [Warehouse permissions](#warehouse-permissions)).
- **`fetch-manifest`**: the dbt platform API returned an unexpected status, a network error,
  or a response that is not a manifest.

### Exit 4 — ownership conflict

`DBT_PROJECT` already holds this `project` key, published from a different repository
(`repo_url`). Two repositories are using the same key. Give one of them a different
`project` in `agents_schema.yml`. If the project really has moved, run publish once with
`--force-takeover`.

### Other problems

- **Lineage queries are slow on very large DAGs.** The analyst skill's recursive
  queries stop at depth 20. DAGs with many diamonds can produce many paths, so filter
  on `project`, or lower the depth.
- **Another project's rows disappeared.** Someone ran the dbt Labs tool against the
  schema. Re-publish every project. See
  [Migrating from the dbt Labs tool](#migrating-from-the-dbt-labs-tool).
- **Databricks `ConcurrentAppendException` in logs.** Two publishes collided. The swap
  is retried automatically. Serialise publishes with `concurrency` or `resource_group`.

## Migrating from the dbt Labs tool

Skip this section unless a schema was already filled by the dbt Labs `agents_schema`
tool. Starting fresh needs none of it.

1. **Credentials.** Keep your `WAREHOUSE_CREDENTIALS` secret. The shapes are identical.
2. **Config.** Run `dbt-agents-schema init`, set `project` (defaults to the dbt project
   name) and point the `prod` environment at your existing agents schema.
3. **Skills.** Keep your skill files in `agents/skills/`. The front matter convention
   (`uses.schemas`, `uses.tables`) is the same. Run `dbt-agents-schema check`. It now
   fails on `uses` entries that match no published model (`skill_unresolved_uses`). Add
   schemas dbt does not build to `check.external_schemas`.
4. **First publish.** The first publish migrates the tables in place. It runs
   `ALTER TABLE ... ADD COLUMN` for the new columns (`project`, `package_name`, `alias`,
   ...) and creates `DBT_PROJECT`. It never drops a table or column. Rows the dbt Labs
   tool wrote have `project IS NULL`. They are removed on the first publish, and the
   report shows how many. Each project then re-publishes its own rows.
5. **Switch every project.** Once a schema is migrated, stop running the dbt Labs tool
   against it. That tool recreates the tables, which drops the new columns and every
   other project's rows. Remove its CI job in the same change that adds this one.
6. **Agents.** No change needed. The `ROOT` keys `overview`, `model`, `column`,
   `dependency` and `skill_use` are still present. To see one project only, agents can
   filter on `project`. The built-in analyst skill shows how.
