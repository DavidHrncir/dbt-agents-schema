"""Build the publish plan: every row one publish writes (SPEC 5 and 6 step 3).

Pure function of config + manifest + skills + run metadata. No I/O beyond reading the
built-in analyst skill text shipped inside the package.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from importlib import resources
from typing import Any

from dbt_agents_schema import __version__
from dbt_agents_schema.config import Config
from dbt_agents_schema.manifest import Manifest, read_models
from dbt_agents_schema.semantic import EMPTY, SemanticContent
from dbt_agents_schema.skills import SkillSet

SPEC_VERSION = 2
PROVIDER = "dbt"
WAREHOUSES = ("snowflake", "bigquery", "databricks", "duckdb")
ANALYST_SKILL_KEY = "skill/dbt-agents-schema-analyst"
SHARED_ROOT_KEYS = (
    "overview",
    "project",
    "model",
    "column",
    "dependency",
    "skill_use",
    "semantic_layer",
    "semantic_model",
    "semantic_entity",
    "semantic_dimension",
    "metric",
    "metric_group_by",
    "saved_query",
)

SEMANTIC_TABLES = (
    "DBT_SEMANTIC_MODEL",
    "DBT_SEMANTIC_ENTITY",
    "DBT_SEMANTIC_DIMENSION",
    "DBT_METRIC",
    "DBT_METRIC_GROUP_BY",
    "DBT_SAVED_QUERY",
)
TABLES = (
    "ROOT",
    "DBT_PROJECT",
    "DBT_MODEL",
    "DBT_COLUMN",
    "DBT_DEPENDENCY",
    "SKILL_USE",
    *SEMANTIC_TABLES,
)
PROJECT_TABLES = TABLES[1:]

TABLE_COLUMNS: Mapping[str, tuple[str, ...]] = {
    "ROOT": ("provider", "key", "content"),
    "DBT_PROJECT": (
        "project",
        "dbt_project_name",
        "owner",
        "description",
        "environment",
        "repo_url",
        "git_sha",
        "git_branch",
        "dbt_version",
        "manifest_generated_at",
        "publisher_version",
        "spec_version",
        "published_at",
        "model_count",
        "column_count",
        "dependency_count",
        "skill_count",
        "semantic_model_count",
        "metric_count",
        "saved_query_count",
        "semantic_layer_host",
        "semantic_layer_environment_id",
    ),
    "DBT_MODEL": (
        "project",
        "unique_id",
        "name",
        "package_name",
        "database_name",
        "schema_name",
        "alias",
        "relation_name",
        "materialization",
        "access",
        "description",
        "file_path",
        "tags",
        "meta",
    ),
    "DBT_COLUMN": ("project", "model_id", "column_name", "data_type", "description", "meta"),
    "DBT_DEPENDENCY": (
        "project",
        "upstream_id",
        "downstream_id",
        "upstream_type",
        "downstream_type",
        "upstream_project",
    ),
    "SKILL_USE": ("project", "provider", "skill_key", "use_kind", "object_ref"),
    "DBT_SEMANTIC_MODEL": (
        "project",
        "name",
        "unique_id",
        "model_id",
        "label",
        "description",
        "relation_name",
        "database_name",
        "schema_name",
        "alias",
        "primary_entity",
        "agg_time_dimension",
        "meta",
    ),
    "DBT_SEMANTIC_ENTITY": (
        "project",
        "semantic_model",
        "name",
        "entity_type",
        "expr",
        "label",
        "description",
    ),
    "DBT_SEMANTIC_DIMENSION": (
        "project",
        "semantic_model",
        "name",
        "qualified_name",
        "dimension_type",
        "expr",
        "time_granularity",
        "label",
        "description",
    ),
    "DBT_METRIC": (
        "project",
        "name",
        "unique_id",
        "label",
        "metric_type",
        "description",
        "semantic_model",
        "agg",
        "expr",
        "agg_time_dimension",
        "metric_filter",
        "input_metrics",
        "type_params",
        "meta",
    ),
    "DBT_METRIC_GROUP_BY": (
        "project",
        "metric_name",
        "group_by",
        "group_by_type",
        "semantic_model",
        "dimension_name",
        "entity_path",
        "time_granularity",
        "description",
    ),
    "DBT_SAVED_QUERY": (
        "project",
        "name",
        "unique_id",
        "label",
        "description",
        "metrics",
        "group_by",
        "where_filters",
        "order_by",
        "query_limit",
        "exports",
    ),
}

PRIMARY_KEYS: Mapping[str, tuple[str, ...]] = {
    "ROOT": ("provider", "key"),
    "DBT_PROJECT": ("project",),
    "DBT_MODEL": ("project", "unique_id"),
    "DBT_COLUMN": ("project", "model_id", "column_name"),
    "DBT_DEPENDENCY": ("project", "upstream_id", "downstream_id"),
    "SKILL_USE": ("project", "skill_key", "use_kind", "object_ref"),
    "DBT_SEMANTIC_MODEL": ("project", "name"),
    "DBT_SEMANTIC_ENTITY": ("project", "semantic_model", "name"),
    "DBT_SEMANTIC_DIMENSION": ("project", "semantic_model", "name"),
    "DBT_METRIC": ("project", "name"),
    "DBT_METRIC_GROUP_BY": ("project", "metric_name", "group_by"),
    "DBT_SAVED_QUERY": ("project", "name"),
}

Row = Mapping[str, Any]

_SHARED_ROOT_CONTENT: Mapping[str, str] = {
    "overview": (
        "# dbt agents schema\n\n"
        "This schema holds metadata about one or more dbt projects, published by "
        "dbt-agents-schema. Every row in the DBT_* and SKILL_USE tables carries a "
        "`project` column naming the dbt project that owns it; filter on it to look at "
        "one project. Tables: ROOT (this catalog of keys and markdown content), "
        "DBT_PROJECT (one row per published project), DBT_MODEL, DBT_COLUMN, "
        "DBT_DEPENDENCY (model lineage) and SKILL_USE (which schemas and tables each "
        "skill uses). Projects with a dbt Semantic Layer also publish DBT_SEMANTIC_MODEL, "
        "DBT_SEMANTIC_ENTITY, DBT_SEMANTIC_DIMENSION, DBT_METRIC, DBT_METRIC_GROUP_BY and "
        "DBT_SAVED_QUERY; read ROOT key `semantic_layer` before answering any metric "
        "question. Project overviews are under ROOT keys `project/<project>`, skills "
        "under `skill/<project>/<path>`. Start with "
        "`SELECT * FROM DBT_PROJECT ORDER BY project`.\n"
    ),
    "project": (
        "# DBT_PROJECT\n\n"
        "One row per dbt project published into this schema, keyed by `project`. "
        "Columns: project, dbt_project_name, owner, description, environment, repo_url, "
        "git_sha, git_branch, dbt_version, manifest_generated_at, publisher_version, "
        "spec_version, published_at, model_count, column_count, dependency_count, "
        "skill_count, semantic_model_count, metric_count, saved_query_count, "
        "semantic_layer_host, semantic_layer_environment_id (the dbt platform host and "
        "deployment environment whose Semantic Layer serves this project's metrics; "
        "null when not configured).\n"
    ),
    "semantic_layer": (
        "# dbt Semantic Layer: how to answer metric questions\n\n"
        "DBT_METRIC lists governed metrics. MetricFlow compiles each request to "
        "deterministic SQL from these definitions, so a governed number must come from "
        "the dbt Semantic Layer, not from SQL you write.\n\n"
        "1. Match the question to DBT_METRIC (name, label, description) for the project.\n"
        "2. Take valid `group_by` names from DBT_METRIC_GROUP_BY for that metric: "
        "`metric_time` (needs a grain: day, week, month, quarter or year, not finer than "
        "time_granularity), dimensions such as `plant__plant_name`, time dimensions, and "
        "entities. Use the same names inside `where` as `{{ Dimension('<name>') }}`, "
        "`{{ TimeDimension('<name>', '<grain>') }}` or `{{ Entity('<name>') }}`.\n"
        "3. Check DBT_SAVED_QUERY first: a saved query is a curated request you can run "
        "as is.\n"
        "4. Execute through the dbt MCP server (tool `query_metrics`, or "
        "`get_metrics_compiled_sql` to show the SQL) against the deployment environment "
        "in DBT_PROJECT.semantic_layer_environment_id. Pass metrics, group_by, where, "
        "order_by and limit; the result is rows, one column per group-by and metric.\n"
        "5. Only when no governed metric fits, write SQL against the models in "
        "DBT_MODEL, and say the number is not governed.\n\n"
        "DBT_METRIC_GROUP_BY is derived by dbt-agents-schema from the semantic "
        "manifest. If the Semantic Layer rejects a name, call the MCP tool "
        "`get_dimensions` for the authoritative list. Respect metric descriptions: some "
        "say to always slice by a dimension (for example a currency).\n"
    ),
    "semantic_model": (
        "# DBT_SEMANTIC_MODEL\n\n"
        "One row per dbt semantic model, keyed by (project, name). Columns: project, "
        "name, unique_id, model_id (joins to DBT_MODEL.unique_id), label, description, "
        "relation_name (the table MetricFlow reads), database_name, schema_name, alias, "
        "primary_entity, agg_time_dimension, meta (JSON object).\n"
    ),
    "semantic_entity": (
        "# DBT_SEMANTIC_ENTITY\n\n"
        "One row per entity (join key) of a semantic model, keyed by (project, "
        "semantic_model, name). entity_type is primary, unique, natural or foreign; "
        "MetricFlow joins a model to another model that holds the same entity as "
        "primary, unique or natural. Columns: project, semantic_model, name, "
        "entity_type, expr (the column or SQL), label, description.\n"
    ),
    "semantic_dimension": (
        "# DBT_SEMANTIC_DIMENSION\n\n"
        "One row per dimension of a semantic model, keyed by (project, semantic_model, "
        "name). qualified_name is the name to group by from the model itself "
        "(`<primary entity>__<dimension>`). dimension_type is categorical or time; "
        "time_granularity is the finest grain of a time dimension. Columns: project, "
        "semantic_model, name, qualified_name, dimension_type, expr, time_granularity, "
        "label, description.\n"
    ),
    "metric": (
        "# DBT_METRIC\n\n"
        "One row per governed dbt metric, keyed by (project, name). Query it through "
        "the dbt Semantic Layer (ROOT key `semantic_layer`). metric_type is simple, "
        "ratio, derived, cumulative or conversion. Simple metrics carry semantic_model, "
        "agg, expr and agg_time_dimension; ratio and derived metrics list their inputs "
        "in input_metrics (JSON array). metric_filter is the metric's own where filter. "
        "type_params (JSON) holds the full definition. Columns: project, name, "
        "unique_id, label, metric_type, description, semantic_model, agg, expr, "
        "agg_time_dimension, metric_filter, input_metrics, type_params, meta.\n"
    ),
    "metric_group_by": (
        "# DBT_METRIC_GROUP_BY\n\n"
        "Every name you can pass in `group_by` (and reference in `where`) for a metric, "
        "keyed by (project, metric_name, group_by). group_by_type is time_dimension, "
        "dimension or entity. semantic_model and dimension_name say where the value "
        "comes from; entity_path (JSON array) is the join path MetricFlow takes. A ratio "
        "or derived metric lists only names valid for all its inputs. Columns: project, "
        "metric_name, group_by, group_by_type, semantic_model, dimension_name, "
        "entity_path, time_granularity, description.\n"
    ),
    "saved_query": (
        "# DBT_SAVED_QUERY\n\n"
        "Curated Semantic Layer requests, keyed by (project, name). metrics, group_by "
        "(`Dimension('...')` / `TimeDimension('...', '<grain>')` strings), where_filters, "
        "order_by and exports are JSON arrays; query_limit is the row limit. Run one "
        "through the dbt MCP server with the same metrics, group_by and where.\n"
    ),
    "model": (
        "# DBT_MODEL\n\n"
        "One row per published dbt model, keyed by (project, unique_id). Columns: "
        "project, unique_id, name, package_name, database_name, schema_name, alias, "
        "relation_name (null for ephemeral models), materialization, access, "
        "description, file_path, tags (JSON array), meta (JSON object). Query a model "
        "through relation_name, or database_name.schema_name.alias.\n"
    ),
    "column": (
        "# DBT_COLUMN\n\n"
        "One row per documented column of a published model, keyed by (project, "
        "model_id, column_name). model_id joins to DBT_MODEL.unique_id within the same "
        "project. Columns: project, model_id, column_name, data_type, description, meta "
        "(JSON object).\n"
    ),
    "dependency": (
        "# DBT_DEPENDENCY\n\n"
        "One row per lineage edge into a published model, keyed by (project, "
        "upstream_id, downstream_id). upstream_type is the node type (model, source, "
        "seed, snapshot, ...); downstream_type is always model. upstream_project is the "
        "publishing project when the upstream node is in its manifest, else null. Join "
        "upstream_id or downstream_id to DBT_MODEL.unique_id; the same model may be "
        "published by several projects.\n"
    ),
    "skill_use": (
        "# SKILL_USE\n\n"
        "Which schemas and tables each skill declares in its `uses` frontmatter, keyed "
        "by (project, skill_key, use_kind, object_ref). provider is always dbt; "
        "skill_key is the ROOT key of the skill; use_kind is `schema` or `table`.\n"
    ),
}


@dataclass(frozen=True)
class RunMetadata:
    """Facts about this publish that do not come from config, manifest or skills."""

    environment: str
    warehouse: str
    published_at: datetime
    repo_url: str | None = None
    git_sha: str | None = None
    git_branch: str | None = None
    publisher_version: str = field(default=__version__)

    def __post_init__(self) -> None:
        if self.published_at.tzinfo is None:
            raise ValueError("RunMetadata.published_at must be timezone-aware (UTC)")
        object.__setattr__(self, "published_at", self.published_at.astimezone(UTC))
        if self.warehouse not in WAREHOUSES:
            raise ValueError(
                f"unsupported warehouse {self.warehouse!r}; expected one of: "
                f"{', '.join(WAREHOUSES)}"
            )


@dataclass(frozen=True)
class Plan:
    """Every row one publish writes, per table, sorted by primary key."""

    project: str
    warehouse: str
    tables: Mapping[str, tuple[Row, ...]]

    def rows(self, table: str) -> tuple[Row, ...]:
        return self.tables[table]

    def counts(self) -> dict[str, int]:
        return {table: len(self.tables[table]) for table in TABLES}


def analyst_skill(warehouse: str) -> str:
    """Built-in analyst skill body for `warehouse` (SPEC 9)."""
    return _analyst_skill_text(warehouse)


@cache
def _analyst_skill_text(warehouse: str) -> str:
    return (
        resources.files("dbt_agents_schema")
        .joinpath(f"skills/{warehouse}.md")
        .read_text(encoding="utf-8")
    )


def build_plan(
    config: Config,
    manifest: Manifest,
    skills: SkillSet,
    run: RunMetadata,
    *,
    root_package: str | None = None,
    semantic: SemanticContent = EMPTY,
) -> Plan:
    """`root_package` overrides `metadata.project_name` as the root package (pass the
    `dbt_project.yml` name when the manifest has none; see `CheckResult.root_package`).
    `semantic` holds the records read from `semantic_manifest.json` (SPEC 5.8-5.13)."""
    project = config.project
    content = read_models(
        manifest,
        project=project,
        root_package=root_package,
        include_packages=config.include_packages,
        exclude_packages=config.exclude_packages,
        inherit_model_meta=config.column_meta == "inherit_model",
    )
    models = [
        _row("DBT_MODEL", **_fields(m), tags=list(m.tags), meta=dict(m.meta))
        for m in content.models
    ]
    columns = [_row("DBT_COLUMN", **_fields(c), meta=dict(c.meta)) for c in content.columns]
    deps = [_row("DBT_DEPENDENCY", **_fields(d)) for d in content.dependencies]

    uses: dict[tuple[str, str, str], Row] = {}
    for skill in skills.skills:
        for kind, refs in (("schema", skill.uses_schemas), ("table", skill.uses_tables)):
            for ref in refs:
                uses[(skill.key, kind, ref)] = _row(
                    "SKILL_USE",
                    project=project,
                    provider=PROVIDER,
                    skill_key=skill.key,
                    use_kind=kind,
                    object_ref=ref,
                )

    project_row = _row(
        "DBT_PROJECT",
        project=project,
        dbt_project_name=manifest.project_name,
        owner=config.owner,
        description=config.description,
        environment=run.environment,
        repo_url=run.repo_url,
        git_sha=run.git_sha,
        git_branch=run.git_branch,
        dbt_version=manifest.dbt_version,
        manifest_generated_at=manifest.generated_at,
        publisher_version=run.publisher_version,
        spec_version=SPEC_VERSION,
        published_at=run.published_at,
        model_count=len(models),
        column_count=len(columns),
        dependency_count=len(deps),
        skill_count=len(skills.skills),
        semantic_model_count=len(semantic.semantic_models),
        metric_count=len(semantic.metrics),
        saved_query_count=len(semantic.saved_queries),
        semantic_layer_host=config.semantic_layer.host,
        semantic_layer_environment_id=config.semantic_layer.environment_id,
    )

    root: list[Row] = [
        _row("ROOT", provider=PROVIDER, key=key, content=text)
        for key, text in _SHARED_ROOT_CONTENT.items()
    ]
    root.append(
        _row("ROOT", provider=PROVIDER, key=ANALYST_SKILL_KEY, content=analyst_skill(run.warehouse))
    )
    root.append(
        _row("ROOT", provider=PROVIDER, key=f"project/{project}", content=_overview(project_row))
    )
    root.extend(
        _row("ROOT", provider=PROVIDER, key=s.key, content=s.content) for s in skills.skills
    )

    tables: dict[str, list[Row]] = {
        "ROOT": root,
        "DBT_PROJECT": [project_row],
        "DBT_MODEL": models,
        "DBT_COLUMN": columns,
        "DBT_DEPENDENCY": deps,
        "SKILL_USE": list(uses.values()),
        **_semantic_rows(semantic),
    }
    return Plan(
        project=project,
        warehouse=run.warehouse,
        tables={t: tuple(sorted(tables[t], key=_pk_sorter(t))) for t in TABLES},
    )


def plan_to_json(plan: Plan) -> dict[str, Any]:
    """JSON-ready view of a plan (timestamps as ISO 8601). Used for golden files and
    `--dry-run` output."""
    return {
        "project": plan.project,
        "warehouse": plan.warehouse,
        "tables": {
            table: [{k: _jsonable(v) for k, v in row.items()} for row in plan.rows(table)]
            for table in TABLES
        },
    }


# --- internals ---------------------------------------------------------------------


def _semantic_rows(semantic: SemanticContent) -> dict[str, list[Row]]:
    return {
        "DBT_SEMANTIC_MODEL": [
            _row("DBT_SEMANTIC_MODEL", **_fields(r), meta=dict(r.meta))
            for r in semantic.semantic_models
        ],
        "DBT_SEMANTIC_ENTITY": [
            _row("DBT_SEMANTIC_ENTITY", **_fields(r)) for r in semantic.entities
        ],
        "DBT_SEMANTIC_DIMENSION": [
            _row("DBT_SEMANTIC_DIMENSION", **_fields(r)) for r in semantic.dimensions
        ],
        "DBT_METRIC": [
            _row(
                "DBT_METRIC",
                **{
                    **_fields(r),
                    "input_metrics": list(r.input_metrics),
                    "type_params": dict(r.type_params),
                },
                meta=dict(r.meta),
            )
            for r in semantic.metrics
        ],
        "DBT_METRIC_GROUP_BY": [
            _row("DBT_METRIC_GROUP_BY", **{**_fields(r), "entity_path": list(r.entity_path)})
            for r in semantic.group_bys
        ],
        "DBT_SAVED_QUERY": [
            _row(
                "DBT_SAVED_QUERY",
                **{
                    **_fields(r),
                    "metrics": list(r.metrics),
                    "group_by": list(r.group_by),
                    "where_filters": list(r.where_filters),
                    "order_by": list(r.order_by),
                    "exports": [dict(e) for e in r.exports],
                },
            )
            for r in semantic.saved_queries
        ],
    }


def _fields(record: Any) -> dict[str, Any]:
    return {k: v for k, v in vars(record).items() if k not in ("tags", "meta")}


def _row(table: str, **values: Any) -> Row:
    columns = TABLE_COLUMNS[table]
    unknown = set(values) - set(columns)
    missing = set(columns) - set(values)
    if unknown or missing:
        raise ValueError(f"{table}: unknown columns {sorted(unknown)}, missing {sorted(missing)}")
    return {c: values[c] for c in columns}


def _pk_sorter(table: str) -> Any:
    pk = PRIMARY_KEYS[table]
    return lambda row: tuple(row[c] for c in pk)


def _jsonable(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _overview(row: Row) -> str:
    def show(value: Any) -> str:
        if value is None or value == "":
            return "unknown"
        return value.isoformat() if isinstance(value, datetime) else str(value)

    project = row["project"]
    return (
        f"# Project `{project}`\n\n"
        f"- project: {project}\n"
        f"- dbt project name: {show(row['dbt_project_name'])}\n"
        f"- owner: {show(row['owner'])}\n"
        f"- description: {show(row['description'])}\n"
        f"- environment: {show(row['environment'])}\n"
        f"- repository: {show(row['repo_url'])}\n"
        f"- git SHA: {show(row['git_sha'])}\n"
        f"- git branch: {show(row['git_branch'])}\n"
        f"- dbt version: {show(row['dbt_version'])}\n"
        f"- published at: {show(row['published_at'])}\n"
        f"- models: {row['model_count']}\n"
        f"- columns: {row['column_count']}\n"
        f"- dependencies: {row['dependency_count']}\n"
        f"- skills: {row['skill_count']}\n"
        f"- semantic models: {row['semantic_model_count']}\n"
        f"- metrics: {row['metric_count']}\n"
        f"- saved queries: {row['saved_query_count']}\n\n"
        + _semantic_overview(row)
        + "Rows in DBT_MODEL, DBT_COLUMN, DBT_DEPENDENCY and SKILL_USE carry `project`. "
        "To see only this project's models:\n\n"
        "```sql\n"
        "SELECT name, schema_name, alias, description\n"
        "FROM DBT_MODEL\n"
        f"WHERE project = '{project}'\n"
        "ORDER BY name;\n"
        "```\n"
    )


def _semantic_overview(row: Row) -> str:
    """How this project's metrics are executed (ROOT `project/<project>`)."""
    if not row["metric_count"]:
        return ""
    host, env_id = row["semantic_layer_host"], row["semantic_layer_environment_id"]
    where = (
        f"the dbt platform at {host}, deployment environment {env_id}"
        if host and env_id
        else (
            f"deployment environment {env_id}"
            if env_id
            else "the project's dbt platform deployment environment (not configured here)"
        )
    )
    project = row["project"]
    return (
        "## Governed metrics\n\n"
        f"This project defines {row['metric_count']} metrics in the dbt Semantic Layer, "
        f"served by {where}. Answer metric questions with the dbt MCP tool "
        "`query_metrics` (see ROOT key `semantic_layer`), not with hand-written SQL. "
        "Find a metric and its valid group-by names:\n\n"
        "```sql\n"
        "SELECT m.name, m.label, m.metric_type, m.description, g.group_by, g.group_by_type\n"
        "FROM DBT_METRIC m\n"
        "JOIN DBT_METRIC_GROUP_BY g\n"
        "  ON g.project = m.project AND g.metric_name = m.name\n"
        f"WHERE m.project = '{project}'\n"
        "ORDER BY m.name, g.group_by;\n"
        "```\n\n"
    )
