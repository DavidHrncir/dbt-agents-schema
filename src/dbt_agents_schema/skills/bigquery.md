# dbt agents schema analyst (bigquery)

Use this skill to answer questions about the dbt projects published into this agents
schema: which projects exist, what their models and columns mean, how models depend on
each other (also across projects), which project skills apply, and which governed
metrics the dbt Semantic Layer serves.

**Read-only.** Run `SELECT` statements only. Never `INSERT`, `UPDATE`, `DELETE`,
`MERGE`, `CREATE`, `ALTER` or `DROP` anything in this schema; publishing is done by CI.

Either set the agents dataset as the job's default dataset, or qualify each table with
backticks, as in `` `<project>.<agents dataset>.ROOT` `` (backticks are required when the
project id contains `-`). Table names are uppercase and case-sensitive
in BigQuery; column names are lowercase.

The example values (`'finance'`, `'revenue'`, `'model.finance.fct_revenue'`,
`'model.shared_pkg.dim_calendar'`, `'skill/finance/revenue_overview'`, `'revenue_usd'`,
`'customer__tier'`) are placeholders.
Replace them with values you found in the earlier steps.

## 1. Start at ROOT

`ROOT` holds the description of every table and one overview per project
(`project/<project>`). Read it first.

```sql
SELECT key, content
FROM ROOT
WHERE provider = 'dbt'
ORDER BY key;
```

## 2. See which projects are present

Many dbt projects share this schema. `DBT_PROJECT` has one row per project.

```sql
SELECT project, dbt_project_name, owner, description, environment, repo_url,
       git_sha, published_at, model_count, column_count
FROM DBT_PROJECT
ORDER BY project;
```

Read one project's overview:

```sql
SELECT content
FROM ROOT
WHERE provider = 'dbt' AND key = 'project/' || 'finance';
```

## 3. Filter to one project

Every row in every `DBT_*` table carries `project`. Filter on it whenever the question is
about one project; leave it out to search across all of them.

```sql
SELECT name, materialization, access, relation_name, description
FROM DBT_MODEL
WHERE project = 'finance'
ORDER BY name;
```

## 4. Find a model by name or description

```sql
SELECT project, unique_id, name, relation_name, description
FROM DBT_MODEL
WHERE LOWER(name) LIKE '%revenue%'
   OR LOWER(description) LIKE '%revenue%'
ORDER BY project, name;
```

Use `relation_name` (the fully qualified table or view) when you query the model's data.
`tags` and `meta` hold extra context: `tags` and `meta` are `JSON`. Read a key with `JSON_VALUE(meta, '$.<key>')` and expand an array with `UNNEST(JSON_QUERY_ARRAY(tags))`.

```sql
SELECT name, tags, JSON_VALUE(meta, '$.owner') AS meta_owner
FROM DBT_MODEL
WHERE project = 'finance'
ORDER BY name;
```

## 5. Read a model's columns

`DBT_COLUMN.model_id` is the model's `unique_id`. Join on `project` too.

```sql
SELECT c.column_name, c.data_type, c.description
FROM DBT_COLUMN AS c
JOIN DBT_MODEL AS m
  ON m.project = c.project AND m.unique_id = c.model_id
WHERE m.project = 'finance' AND m.name = 'fct_revenue'
ORDER BY c.column_name;
```

## 6. Lineage

`DBT_DEPENDENCY` has one row per edge, `upstream_id` → `downstream_id`. Upstream ids can
be models, sources, seeds or snapshots (`upstream_type`). Walk edges by `unique_id`
without filtering on `project`, so lineage crosses projects; then join back to
`DBT_MODEL` on `unique_id` to see which project publishes each model. Nodes that are not
published models (sources, seeds) have no `DBT_MODEL` row.

Everything upstream of a model:

```sql
WITH RECURSIVE upstream AS (
  SELECT d.upstream_id AS unique_id, d.upstream_type AS node_type, 1 AS depth
  FROM DBT_DEPENDENCY AS d
  WHERE d.downstream_id = 'model.finance.fct_revenue'
  UNION ALL
  SELECT d.upstream_id AS unique_id, d.upstream_type AS node_type, u.depth + 1 AS depth
  FROM DBT_DEPENDENCY AS d
  JOIN upstream AS u ON d.downstream_id = u.unique_id
  WHERE u.depth < 20
)
SELECT DISTINCT u.unique_id, u.node_type, u.depth, m.project, m.name, m.description
FROM upstream AS u
LEFT JOIN DBT_MODEL AS m ON m.unique_id = u.unique_id
ORDER BY u.depth, u.unique_id;
```

Everything downstream of a model, in any project:

```sql
WITH RECURSIVE downstream AS (
  SELECT d.downstream_id AS unique_id, 1 AS depth
  FROM DBT_DEPENDENCY AS d
  WHERE d.upstream_id = 'model.shared_pkg.dim_calendar'
  UNION ALL
  SELECT d.downstream_id AS unique_id, w.depth + 1 AS depth
  FROM DBT_DEPENDENCY AS d
  JOIN downstream AS w ON d.upstream_id = w.unique_id
  WHERE w.depth < 20
)
SELECT DISTINCT w.unique_id, w.depth, m.project, m.name, m.description
FROM downstream AS w
JOIN DBT_MODEL AS m ON m.unique_id = w.unique_id
ORDER BY w.depth, m.project, w.unique_id;
```

## 7. Skills

Projects publish their own skills as `ROOT` rows keyed `skill/<project>/<path>`. List
them, then read the ones that match the question:

```sql
SELECT key
FROM ROOT
WHERE provider = 'dbt' AND key LIKE 'skill/%'
ORDER BY key;
```

```sql
SELECT content
FROM ROOT
WHERE provider = 'dbt' AND key = 'skill/finance/revenue_overview';
```

`SKILL_USE` records which schemas and tables each skill is about (`use_kind` is `schema`
or `table`). Use it to find the skills that apply to the objects you are working with:

```sql
SELECT project, skill_key, use_kind, object_ref
FROM SKILL_USE
ORDER BY project, skill_key, use_kind, object_ref;
```

## 8. Governed metrics (dbt Semantic Layer)

When a question asks for a number (revenue, a rate, a count over time), check for a
governed metric **before** writing SQL. A metric in `DBT_METRIC` is defined once in the
dbt project and compiled to the same SQL every time by the dbt Semantic Layer, so take
the number from there, not from a query you write against the models.

Find candidate metrics (read the description: it may say how the metric must be sliced,
for example by currency):

```sql
SELECT project, name, label, metric_type, description, input_metrics, metric_filter
FROM DBT_METRIC
WHERE LOWER(name) LIKE '%revenue%'
   OR LOWER(label) LIKE '%revenue%'
   OR LOWER(description) LIKE '%revenue%'
ORDER BY project, name;
```

List the names you may pass as `group_by` for that metric. `metric_time` is the metric's
own time axis; give it a grain (day, week, month, quarter or year) no finer than
`time_granularity`:

```sql
SELECT group_by, group_by_type, time_granularity, description
FROM DBT_METRIC_GROUP_BY
WHERE project = 'finance' AND metric_name = 'revenue_usd'
ORDER BY group_by_type, group_by;
```

Check for a curated saved query that already answers the question:

```sql
SELECT name, label, description, metrics, group_by, where_filters
FROM DBT_SAVED_QUERY
WHERE project = 'finance'
ORDER BY name;
```

Find where the project's Semantic Layer runs:

```sql
SELECT project, semantic_layer_host, semantic_layer_environment_id, metric_count
FROM DBT_PROJECT
WHERE metric_count > 0
ORDER BY project;
```

Then run the metric with the dbt MCP server tool `query_metrics` (use
`get_metrics_compiled_sql` with the same arguments to show the SQL). Use only names from
`DBT_METRIC_GROUP_BY`, in `group_by` and inside `where`:

```json
{
  "metrics": ["revenue_usd"],
  "group_by": [
    {"name": "metric_time", "type": "time_dimension", "grain": "MONTH"},
    {"name": "customer__tier", "type": "dimension"}
  ],
  "where": "{{ TimeDimension('metric_time', 'DAY') }} >= '2026-01-01'",
  "order_by": [{"name": "metric_time", "grain": "MONTH", "descending": true}],
  "limit": 12
}
```

The result is rows with one column per group-by and metric (`metric_time__month`,
`customer__tier`, `revenue_usd`). If the Semantic Layer rejects a name, call the MCP
tool `get_dimensions` for the authoritative list. If no metric fits the question, answer
with SQL against `DBT_MODEL` and say that the number is not a governed metric.
