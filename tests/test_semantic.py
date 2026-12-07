"""dbt Semantic Layer publishing (SPEC 5.8-5.13): reading semantic_manifest.json, the
derived DBT_METRIC_GROUP_BY table, check rules, config, fetch and an end-to-end publish."""

from __future__ import annotations

import io
import json
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest
from fakes import MANIFESTS, PROJECTS

from dbt_agents_schema.check import check_project
from dbt_agents_schema.config import ConfigError, ResolvedTarget, load_config
from dbt_agents_schema.fetch import FetchError, HttpResponse, artifact_url, fetch_manifest
from dbt_agents_schema.manifest import Manifest, load_manifest
from dbt_agents_schema.plan import SEMANTIC_TABLES
from dbt_agents_schema.publish import GitInfo, publish, unpublish
from dbt_agents_schema.semantic import (
    SemanticManifest,
    SemanticManifestError,
    default_path,
    load_semantic_manifest,
    read_semantic,
    relation_mismatches,
)
from dbt_agents_schema.writers.duckdb import DuckDBWriter

FINANCE_SM = MANIFESTS / "finance.semantic_manifest.json"
MARKETING_SM = MANIFESTS / "marketing.semantic_manifest.json"


def loaded(path: Path) -> SemanticManifest:
    sm = load_semantic_manifest(path)
    assert sm is not None
    return sm


def group_bys(content: Any, metric: str, kind: str | None = None) -> set[str]:
    return {
        g.group_by
        for g in content.group_bys
        if g.metric_name == metric and (kind is None or g.group_by_type == kind)
    }


# --- loading -------------------------------------------------------------------------


def test_default_path() -> None:
    assert default_path(Path("t/manifest.json")) == Path("t/semantic_manifest.json")
    assert default_path(Path("m/finance.json")) == Path("m/finance.semantic_manifest.json")


def test_missing_file_is_none(tmp_path: Path) -> None:
    assert load_semantic_manifest(tmp_path / "semantic_manifest.json") is None


@pytest.mark.parametrize("body", ["{not json", json.dumps({"metrics": []}), json.dumps([1])])
def test_unusable_file_raises(tmp_path: Path, body: str) -> None:
    path = tmp_path / "semantic_manifest.json"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(SemanticManifestError, match="re-run `dbt parse`"):
        load_semantic_manifest(path)


# --- newer YAML format (finance) -----------------------------------------------------


def test_finance_records() -> None:
    content = read_semantic(loaded(FINANCE_SM), project="finance")
    assert [m.name for m in content.semantic_models] == ["customers", "payments", "revenue"]
    revenue = next(m for m in content.semantic_models if m.name == "revenue")
    assert revenue.relation_name == '"memory"."finance_marts"."fct_revenue"'
    assert revenue.primary_entity == "revenue_line"
    assert revenue.agg_time_dimension == "invoice_date"
    dims = {(d.semantic_model, d.name): d for d in content.dimensions}
    assert dims[("customers", "tier")].qualified_name == "customer__tier"
    assert dims[("revenue", "invoice_date")].time_granularity == "day"
    metrics = {m.name: m for m in content.metrics}
    assert (metrics["revenue_usd"].semantic_model, metrics["revenue_usd"].agg) == ("revenue", "sum")
    assert metrics["revenue_usd"].expr == "revenue_usd"
    assert metrics["revenue_usd"].agg_time_dimension == "invoice_date"
    assert metrics["revenue_per_customer"].metric_type == "ratio"
    assert metrics["revenue_per_customer"].input_metrics == ("revenue_usd", "invoiced_customers")
    assert metrics["revenue_per_customer"].semantic_model is None
    assert metrics["unpaid_revenue"].input_metrics == ("revenue_usd", "payments_received")
    assert metrics["payments_received"].metric_filter == (
        "{{ Dimension('payment__paid_at') }} is not null"
    )
    assert {r.project for r in content.metrics} == {"finance"}
    (sq,) = content.saved_queries
    assert sq.metrics == ("revenue_usd",)
    assert sq.group_by == ("TimeDimension('metric_time', 'month')", "Dimension('customer__tier')")
    assert sq.where_filters == ("{{ TimeDimension('metric_time', 'day') }} >= '2026-01-01'",)


def test_finance_group_bys() -> None:
    content = read_semantic(loaded(FINANCE_SM), project="finance")
    assert group_bys(content, "revenue_usd") == {
        "metric_time",
        "revenue_line__invoice_date",
        "customer__tier",
        "revenue_line",
        "customer",
    }
    metric_time = next(
        g
        for g in content.group_bys
        if g.metric_name == "revenue_usd" and g.group_by == "metric_time"
    )
    assert (metric_time.group_by_type, metric_time.time_granularity) == ("time_dimension", "day")
    tier = next(
        g
        for g in content.group_bys
        if g.metric_name == "revenue_usd" and g.group_by == "customer__tier"
    )
    assert (tier.semantic_model, tier.dimension_name, tier.entity_path) == (
        "customers",
        "tier",
        ("customer",),
    )
    # A ratio gets the names valid for both inputs (same semantic model here).
    assert group_bys(content, "revenue_per_customer") == group_bys(content, "revenue_usd")
    # A derived metric over two unrelated models shares only metric_time.
    assert group_bys(content, "unpaid_revenue") == {"metric_time"}


def test_group_bys_can_be_skipped() -> None:
    content = read_semantic(loaded(FINANCE_SM), project="finance", group_bys=False)
    assert content.group_bys == () and len(content.metrics) == 5


# --- older YAML format (marketing) ---------------------------------------------------


def test_marketing_measure_format() -> None:
    content = read_semantic(loaded(MARKETING_SM), project="marketing")
    metrics = {m.name: m for m in content.metrics}
    spend = metrics["spend"]
    assert (spend.semantic_model, spend.agg, spend.expr) == (
        "campaign_performance",
        "sum",
        "spend_usd",
    )
    assert spend.agg_time_dimension == "spend_date"
    assert metrics["cost_per_click"].input_metrics == ("spend", "clicks")
    assert group_bys(content, "spend", "dimension") == {"channel__channel_name"}
    assert group_bys(content, "spend", "time_dimension") == {"metric_time", "campaign__spend_date"}
    assert group_bys(content, "cost_per_click") == group_bys(content, "spend")
    (sq,) = content.saved_queries
    assert sq.query_limit == 100 and sq.exports[0]["name"] == "spend_by_channel"


# --- join rules ----------------------------------------------------------------------


def _sm(name: str, entities: list[tuple[str, str]], dims: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "node_relation": {"relation_name": f"db.s.{name}"},
        "defaults": {"agg_time_dimension": "day"} if "day" in dims else None,
        "entities": [{"name": n, "type": t, "expr": n} for n, t in entities],
        "dimensions": [
            {"name": d, "type": "time" if d == "day" else "categorical", "type_params": None}
            for d in dims
        ],
        "measures": [],
    }


def _metric(name: str, sm: str) -> dict[str, Any]:
    return {
        "name": name,
        "type": "simple",
        "type_params": {
            "metric_aggregation_params": {"semantic_model": sm, "agg": "sum", "expr": "1"}
        },
    }


def test_two_hop_and_no_fan_out(tmp_path: Path) -> None:
    raw = {
        "semantic_models": [
            _sm("receipts", [("receipt", "primary"), ("position", "foreign")], ["day", "late"]),
            _sm("positions", [("position", "primary"), ("material", "foreign")], ["currency"]),
            _sm("materials", [("material", "primary")], ["group"]),
            # Holds `receipt` only as foreign: joining to it would fan out.
            _sm("comments", [("comment", "primary"), ("receipt", "foreign")], ["text"]),
        ],
        "metrics": [_metric("receipt_count", "receipts")],
    }
    path = tmp_path / "semantic_manifest.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    content = read_semantic(loaded(path), project="p")
    assert group_bys(content, "receipt_count", "dimension") == {
        "receipt__late",
        "position__currency",
        "position__material__group",
    }
    assert "metric_time" in group_bys(content, "receipt_count")


# --- check rules ---------------------------------------------------------------------


def _project(
    tmp_path: Path, manifest: Mapping[str, Any] | None = None, semantic: bool = True
) -> Path:
    root = tmp_path / "finance"
    shutil.copytree(PROJECTS / "finance", root)
    (root / "target").mkdir()
    raw = manifest if manifest is not None else json.loads((MANIFESTS / "finance.json").read_text())
    (root / "target" / "manifest.json").write_text(json.dumps(raw), encoding="utf-8")
    if semantic:
        shutil.copy(FINANCE_SM, root / "target" / "semantic_manifest.json")
    return root


def _with_semantic_nodes(relation: str) -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((MANIFESTS / "finance.json").read_text())
    raw["semantic_models"] = {
        "semantic_model.finance.revenue": {
            "name": "revenue",
            "depends_on": {"nodes": ["model.finance.fct_revenue"]},
        }
    }
    raw["metrics"] = {
        "metric.finance.revenue_usd": {"name": "revenue_usd", "config": {"meta": {"x": 1}}}
    }
    raw["nodes"]["model.finance.fct_revenue"]["relation_name"] = relation
    return raw


def test_check_reads_semantic_manifest_and_flags_missing_description(tmp_path: Path) -> None:
    result = check_project(_project(tmp_path))
    assert result.semantic is not None and len(result.semantic.metrics) == 5
    (finding,) = [f for f in result.findings if f.rule == "missing_metric_description"]
    assert "unpaid_revenue" in finding.message and finding.severity == "warning"


def test_semantic_manifest_missing(tmp_path: Path) -> None:
    root = _project(
        tmp_path, _with_semantic_nodes('"memory"."finance_marts"."fct_revenue"'), semantic=False
    )
    result = check_project(root)
    assert result.semantic is None
    (finding,) = [f for f in result.findings if f.rule == "semantic_manifest_missing"]
    assert finding.severity == "warning"
    # A project without semantic definitions needs no semantic manifest.
    assert "semantic_manifest_missing" not in {
        f.rule for f in check_project(_project(tmp_path / "plain", semantic=False)).findings
    }


def test_semantic_manifest_mismatch(tmp_path: Path) -> None:
    root = _project(tmp_path, _with_semantic_nodes('"memory"."finance_prod"."fct_revenue"'))
    findings = [f for f in check_project(root).findings if f.rule == "semantic_manifest_mismatch"]
    (finding,) = findings
    assert finding.severity == "error" and "different `dbt parse`" in finding.message
    manifest = load_manifest(root / "target" / "manifest.json")
    assert relation_mismatches(loaded(FINANCE_SM), manifest) == [
        (
            "revenue",
            '"memory"."finance_marts"."fct_revenue"',
            '"memory"."finance_prod"."fct_revenue"',
        )
    ]


def test_ids_and_meta_from_manifest(tmp_path: Path) -> None:
    raw = _with_semantic_nodes('"memory"."finance_marts"."fct_revenue"')
    manifest = Manifest(
        path=tmp_path / "m.json",
        raw=raw,
        project_name="finance",
        dbt_version=None,
        generated_at=None,
    )
    content = read_semantic(loaded(FINANCE_SM), project="finance", manifest=manifest)
    revenue = next(m for m in content.semantic_models if m.name == "revenue")
    assert (revenue.unique_id, revenue.model_id) == (
        "semantic_model.finance.revenue",
        "model.finance.fct_revenue",
    )
    metric = next(m for m in content.metrics if m.name == "revenue_usd")
    assert metric.unique_id == "metric.finance.revenue_usd" and metric.meta == {"x": 1}


def test_publish_false_skips_semantic(tmp_path: Path) -> None:
    root = _project(tmp_path)
    cfg = (root / "agents_schema.yml").read_text()
    (root / "agents_schema.yml").write_text(cfg + "semantic_layer:\n  publish: false\n")
    assert check_project(root).semantic is None


def test_unreadable_semantic_manifest_is_a_hard_error(tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / "target" / "semantic_manifest.json").write_text("{", encoding="utf-8")
    result = check_project(root)
    assert any(
        f.rule == "semantic_manifest_invalid" and f.severity == "error" for f in result.findings
    )


# --- config --------------------------------------------------------------------------


def test_semantic_layer_config(tmp_path: Path) -> None:
    (tmp_path / "agents_schema.yml").write_text(
        "version: 1\nproject: finance\nsemantic_layer:\n  host: cloud.getdbt.com\n"
        "  environment_id: 123456\n  group_by: false\n"
    )
    sl = load_config(tmp_path).semantic_layer
    assert (sl.publish, sl.group_by, sl.host, sl.environment_id) == (
        True,
        False,
        "cloud.getdbt.com",
        "123456",
    )


def test_semantic_layer_unknown_key_rejected(tmp_path: Path) -> None:
    (tmp_path / "agents_schema.yml").write_text(
        "version: 1\nproject: finance\nsemantic_layer:\n  token: nope\n"
    )
    with pytest.raises(ConfigError, match="semantic_layer"):
        load_config(tmp_path)


# --- fetch ---------------------------------------------------------------------------


class _Http:
    def __init__(self, body: Any) -> None:
        self.body = json.dumps(body).encode()
        self.urls: list[str] = []

    def __call__(self, url: str, headers: Mapping[str, str], timeout: float) -> HttpResponse:
        self.urls.append(url)
        return HttpResponse(200, self.body, "application/json")


def test_fetch_semantic_manifest(tmp_path: Path) -> None:
    assert artifact_url("cloud.getdbt.com", "1", "2", "semantic_manifest.json").endswith(
        "/jobs/2/artifacts/semantic_manifest.json"
    )
    http = _Http({"semantic_models": [], "metrics": []})
    out = tmp_path / "semantic_manifest.json"
    fetch_manifest(
        account_id="1",
        job_id="2",
        host="cloud.getdbt.com",
        token="t",
        out=out,
        http=http,
        artifact="semantic_manifest.json",
    )
    assert out.is_file() and http.urls[0].endswith("semantic_manifest.json")
    with pytest.raises(FetchError, match="not a dbt semantic manifest"):
        fetch_manifest(
            account_id="1",
            job_id="2",
            host="cloud.getdbt.com",
            token="t",
            out=out,
            http=_Http({"metadata": {}}),
            artifact="semantic_manifest.json",
        )


# --- end to end ----------------------------------------------------------------------


def _publish(db: Path, name: str, root: Path | None = None) -> int:
    def factory(target: ResolvedTarget) -> DuckDBWriter:
        return DuckDBWriter.connect(str(db), database=target.database, schema=target.schema)

    outcome = publish(
        root or PROJECTS / name,
        env="prod",
        manifest_path=MANIFESTS / f"{name}.json",
        warehouse="duckdb",
        writer_factory=factory,
        git=GitInfo(repo_url=f"https://github.com/example/{name}", sha="a" * 40, branch="main"),
        now=lambda: datetime(2026, 12, 7, tzinfo=UTC),
        out=io.StringIO(),
        err=io.StringIO(),
    )
    return outcome.exit_code


def _count(db: Path, table: str, project: str) -> int:
    con = duckdb.connect(str(db))
    try:
        row = con.execute(
            f'SELECT count(*) FROM "AGENTS"."{table}" WHERE project = ?', [project]
        ).fetchone()
    finally:
        con.close()
    assert row is not None
    return int(row[0])


def test_publish_and_unpublish_semantic_tables(tmp_path: Path) -> None:
    db = tmp_path / "w.duckdb"
    assert _publish(db, "finance") == 0
    assert _publish(db, "marketing") == 0
    for table in SEMANTIC_TABLES:
        assert _count(db, table, "finance") > 0, table
        assert _count(db, table, "marketing") > 0, table
    con = duckdb.connect(str(db))
    rows = con.execute(
        'SELECT g.group_by FROM "AGENTS"."DBT_METRIC" m JOIN "AGENTS"."DBT_METRIC_GROUP_BY" g '
        "ON g.project = m.project AND g.metric_name = m.name "
        "WHERE m.project = 'finance' AND m.name = 'revenue_usd' ORDER BY g.group_by"
    ).fetchall()
    root = con.execute(
        """SELECT content FROM "AGENTS"."ROOT" WHERE provider = 'dbt' AND key = 'semantic_layer'"""
    ).fetchone()
    con.close()
    assert [r[0] for r in rows] == sorted(
        ["metric_time", "revenue_line__invoice_date", "customer__tier", "revenue_line", "customer"]
    )
    assert root is not None and "query_metrics" in root[0]

    def target(_: ResolvedTarget) -> DuckDBWriter:
        return DuckDBWriter.connect(str(db), database=None, schema="AGENTS")

    code = unpublish(
        PROJECTS / "marketing",
        env="prod",
        warehouse="duckdb",
        writer_factory=target,
        out=io.StringIO(),
        err=io.StringIO(),
    )
    assert code == 0
    for table in SEMANTIC_TABLES:
        assert _count(db, table, "marketing") == 0, table
        assert _count(db, table, "finance") > 0, table


def test_project_overview_names_semantic_layer(tmp_path: Path) -> None:
    root = tmp_path / "finance"
    shutil.copytree(PROJECTS / "finance", root)
    cfg = (root / "agents_schema.yml").read_text()
    (root / "agents_schema.yml").write_text(
        cfg + "semantic_layer:\n  host: cloud.getdbt.com\n  environment_id: 4242\n"
    )
    db = tmp_path / "w.duckdb"
    assert _publish(db, "finance", root) == 0
    con = duckdb.connect(str(db))
    project = con.execute(
        "SELECT semantic_layer_host, semantic_layer_environment_id, metric_count "
        'FROM "AGENTS"."DBT_PROJECT"'
    ).fetchone()
    overview = con.execute(
        """SELECT content FROM "AGENTS"."ROOT" WHERE key = 'project/finance'"""
    ).fetchone()
    con.close()
    assert project == ("cloud.getdbt.com", "4242", 5)
    assert overview is not None
    assert "deployment environment 4242" in overview[0] and "## Governed metrics" in overview[0]
