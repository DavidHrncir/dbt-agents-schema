"""Read a dbt `semantic_manifest.json` into typed records (SPEC 5.8-5.13).

`dbt parse` writes `target/semantic_manifest.json` next to `manifest.json`. It is the
artifact the dbt platform deploys to the Semantic Layer, so publishing from it keeps the
agents schema describing exactly the definitions MetricFlow plans queries from.

Pure logic: reads one file and returns frozen records; never touches a warehouse. Both
YAML formats are read: the newer one (simple metrics carry `metric_aggregation_params`)
and the older one (simple metrics point at a measure of a semantic model).

`DBT_METRIC_GROUP_BY` is derived here, not read: it lists the names an agent may pass in
`group_by` for each metric, following MetricFlow's join rules (local dimensions through
the primary entity, one join to a semantic model whose primary/unique/natural entity the
metric's model holds, and one further join from there). The dbt Semantic Layer stays the
authority: an agent that gets a validation error should fall back to the MCP tool
`get_dimensions`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dbt_agents_schema.manifest import Manifest

SEMANTIC_MANIFEST_FILENAME = "semantic_manifest.json"
METRIC_TIME = "metric_time"
JOIN_TARGET_ENTITY_TYPES = frozenset({"primary", "unique", "natural"})


class SemanticManifestError(Exception):
    """The semantic manifest cannot be used. Maps to exit code 2."""

    def __init__(self, path: Path, message: str) -> None:
        self.path = path
        super().__init__(f"{path}: {message}")


@dataclass(frozen=True)
class SemanticManifest:
    path: Path
    raw: Mapping[str, Any]


@dataclass(frozen=True)
class SemanticModelRecord:
    """One `DBT_SEMANTIC_MODEL` row (SPEC 5.8)."""

    project: str
    name: str
    unique_id: str | None
    model_id: str | None
    label: str | None
    description: str
    relation_name: str | None
    database_name: str | None
    schema_name: str | None
    alias: str | None
    primary_entity: str | None
    agg_time_dimension: str | None
    meta: Mapping[str, Any]


@dataclass(frozen=True)
class EntityRecord:
    """One `DBT_SEMANTIC_ENTITY` row (SPEC 5.9)."""

    project: str
    semantic_model: str
    name: str
    entity_type: str
    expr: str | None
    label: str | None
    description: str


@dataclass(frozen=True)
class DimensionRecord:
    """One `DBT_SEMANTIC_DIMENSION` row (SPEC 5.10)."""

    project: str
    semantic_model: str
    name: str
    qualified_name: str
    dimension_type: str
    expr: str | None
    time_granularity: str | None
    label: str | None
    description: str


@dataclass(frozen=True)
class MetricRecord:
    """One `DBT_METRIC` row (SPEC 5.11)."""

    project: str
    name: str
    unique_id: str | None
    label: str | None
    metric_type: str
    description: str
    semantic_model: str | None
    agg: str | None
    expr: str | None
    agg_time_dimension: str | None
    metric_filter: str | None
    input_metrics: tuple[str, ...]
    type_params: Mapping[str, Any]
    meta: Mapping[str, Any]


@dataclass(frozen=True)
class GroupByRecord:
    """One `DBT_METRIC_GROUP_BY` row (SPEC 5.12)."""

    project: str
    metric_name: str
    group_by: str
    group_by_type: str
    semantic_model: str | None
    dimension_name: str | None
    entity_path: tuple[str, ...]
    time_granularity: str | None
    description: str


@dataclass(frozen=True)
class SavedQueryRecord:
    """One `DBT_SAVED_QUERY` row (SPEC 5.13)."""

    project: str
    name: str
    unique_id: str | None
    label: str | None
    description: str
    metrics: tuple[str, ...]
    group_by: tuple[str, ...]
    where_filters: tuple[str, ...]
    order_by: tuple[str, ...]
    query_limit: int | None
    exports: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class SemanticContent:
    """Published content of one semantic manifest, each tuple sorted by primary key."""

    semantic_models: tuple[SemanticModelRecord, ...] = ()
    entities: tuple[EntityRecord, ...] = ()
    dimensions: tuple[DimensionRecord, ...] = ()
    metrics: tuple[MetricRecord, ...] = ()
    group_bys: tuple[GroupByRecord, ...] = ()
    saved_queries: tuple[SavedQueryRecord, ...] = ()


EMPTY = SemanticContent()


def default_path(manifest_path: Path) -> Path:
    """The semantic manifest that belongs to `manifest_path`: `semantic_manifest.json`
    next to a `manifest.json` (where `dbt parse` writes both), or `<name>.semantic_manifest.json`
    next to a manifest saved as `<name>.json`."""
    if manifest_path.name == "manifest.json":
        return manifest_path.parent / SEMANTIC_MANIFEST_FILENAME
    return manifest_path.with_name(f"{manifest_path.stem}.{SEMANTIC_MANIFEST_FILENAME}")


def load_semantic_manifest(path: Path) -> SemanticManifest | None:
    """Load `semantic_manifest.json`, or return None when the file does not exist."""
    if not path.is_file():
        return None
    try:
        raw: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SemanticManifestError(
            path, f"cannot read semantic manifest as JSON ({exc}); re-run `dbt parse`"
        ) from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("semantic_models"), list):
        raise SemanticManifestError(
            path,
            "not a dbt semantic manifest: missing a `semantic_models` list; re-run `dbt parse`",
        )
    if not isinstance(raw.get("metrics", []), list):
        raise SemanticManifestError(path, "`metrics` is not a list; re-run `dbt parse`")
    return SemanticManifest(path=path, raw=raw)


def manifest_declares_semantics(manifest: Manifest) -> bool:
    """True when `manifest.json` holds semantic models or metrics."""
    return any(
        isinstance(manifest.raw.get(key), dict) and bool(manifest.raw[key])
        for key in ("semantic_models", "metrics")
    )


def read_semantic(
    semantic: SemanticManifest,
    *,
    project: str,
    manifest: Manifest | None = None,
    group_bys: bool = True,
) -> SemanticContent:
    """Build the semantic layer records. `manifest` supplies unique IDs, the backing
    model of each semantic model, and `meta`, which the semantic manifest omits."""
    ids = _manifest_index(manifest)
    models = {
        str(sm["name"]): sm
        for sm in semantic.raw.get("semantic_models") or ()
        if isinstance(sm, dict) and sm.get("name")
    }
    metrics_raw = {
        str(m["name"]): m
        for m in semantic.raw.get("metrics") or ()
        if isinstance(m, dict) and m.get("name")
    }

    sm_rows: list[SemanticModelRecord] = []
    entity_rows: list[EntityRecord] = []
    dim_rows: list[DimensionRecord] = []
    for name, sm in models.items():
        relation = _mapping(sm.get("node_relation"))
        defaults = _mapping(sm.get("defaults"))
        primary = _primary_entity(sm)
        info = ids["semantic_model"].get(name, {})
        sm_rows.append(
            SemanticModelRecord(
                project=project,
                name=name,
                unique_id=info.get("unique_id"),
                model_id=info.get("model_id"),
                label=_str_or_none(sm.get("label")),
                description=str(sm.get("description") or ""),
                relation_name=_str_or_none(relation.get("relation_name")),
                database_name=_str_or_none(relation.get("database")),
                schema_name=_str_or_none(relation.get("schema_name")),
                alias=_str_or_none(relation.get("alias")),
                primary_entity=primary,
                agg_time_dimension=_str_or_none(defaults.get("agg_time_dimension")),
                meta=_meta(sm) or info.get("meta") or {},
            )
        )
        for entity in _items(sm.get("entities")):
            entity_rows.append(
                EntityRecord(
                    project=project,
                    semantic_model=name,
                    name=str(entity["name"]),
                    entity_type=str(entity.get("type") or ""),
                    expr=_str_or_none(entity.get("expr")),
                    label=_str_or_none(entity.get("label")),
                    description=str(entity.get("description") or ""),
                )
            )
        for dim in _items(sm.get("dimensions")):
            dim_name = str(dim["name"])
            dim_rows.append(
                DimensionRecord(
                    project=project,
                    semantic_model=name,
                    name=dim_name,
                    qualified_name=f"{primary}__{dim_name}" if primary else dim_name,
                    dimension_type=str(dim.get("type") or ""),
                    expr=_str_or_none(dim.get("expr")),
                    time_granularity=_time_granularity(dim),
                    label=_str_or_none(dim.get("label")),
                    description=str(dim.get("description") or ""),
                )
            )

    graph = _JoinGraph(models)
    metric_rows: list[MetricRecord] = []
    for name, metric in metrics_raw.items():
        base = _aggregation(metric, models)
        info = ids["metric"].get(name, {})
        metric_rows.append(
            MetricRecord(
                project=project,
                name=name,
                unique_id=info.get("unique_id"),
                label=_str_or_none(metric.get("label")),
                metric_type=str(metric.get("type") or "").lower(),
                description=str(metric.get("description") or ""),
                semantic_model=base.semantic_model,
                agg=base.agg,
                expr=base.expr,
                agg_time_dimension=base.agg_time_dimension,
                metric_filter=_filter_text(metric.get("filter")) or base.filter,
                input_metrics=_input_metrics(metric),
                type_params=_mapping(metric.get("type_params")),
                meta=_meta(metric) or info.get("meta") or {},
            )
        )

    gb_rows: list[GroupByRecord] = []
    if group_bys:
        resolver = _GroupByResolver(project, metrics_raw, models, graph)
        for name in metrics_raw:
            gb_rows.extend(resolver.for_metric(name))

    sq_rows = [
        _saved_query(project, sq, ids["saved_query"].get(str(sq["name"]), {}))
        for sq in _items(semantic.raw.get("saved_queries"))
    ]

    return SemanticContent(
        semantic_models=tuple(sorted(sm_rows, key=lambda r: r.name)),
        entities=tuple(sorted(entity_rows, key=lambda r: (r.semantic_model, r.name))),
        dimensions=tuple(sorted(dim_rows, key=lambda r: (r.semantic_model, r.name))),
        metrics=tuple(sorted(metric_rows, key=lambda r: r.name)),
        group_bys=tuple(sorted(gb_rows, key=lambda r: (r.metric_name, r.group_by))),
        saved_queries=tuple(sorted(sq_rows, key=lambda r: r.name)),
    )


def relation_mismatches(
    semantic: SemanticManifest, manifest: Manifest
) -> list[tuple[str, str, str]]:
    """(semantic model, semantic manifest relation, manifest relation) for every semantic
    model whose backing table differs between the two files: they came from different
    `dbt parse` runs (for example a stale semantic manifest parsed against dev)."""
    index = _manifest_index(manifest)["semantic_model"]
    nodes: Mapping[str, Any] = manifest.raw.get("nodes") or {}
    out: list[tuple[str, str, str]] = []
    for sm in _items(semantic.raw.get("semantic_models")):
        model_id = index.get(str(sm["name"]), {}).get("model_id")
        node = nodes.get(model_id) if model_id else None
        expected = _str_or_none(node.get("relation_name")) if isinstance(node, dict) else None
        actual = _str_or_none(_mapping(sm.get("node_relation")).get("relation_name"))
        if expected and actual and _norm(expected) != _norm(actual):
            out.append((str(sm["name"]), actual, expected))
    return sorted(out)


# --- metric aggregation ------------------------------------------------------------


@dataclass(frozen=True)
class _Aggregation:
    semantic_model: str | None = None
    agg: str | None = None
    expr: str | None = None
    agg_time_dimension: str | None = None
    filter: str | None = None


def _aggregation(
    metric: Mapping[str, Any], models: Mapping[str, Mapping[str, Any]]
) -> _Aggregation:
    """Where a metric aggregates: new-format `metric_aggregation_params`, else the
    measure it references (simple, cumulative) or its conversion base measure."""
    tp = _mapping(metric.get("type_params"))
    params = _mapping(tp.get("metric_aggregation_params"))
    if params.get("semantic_model"):
        sm_name = str(params["semantic_model"])
        return _Aggregation(
            semantic_model=sm_name,
            agg=_str_or_none(params.get("agg")),
            expr=_str_or_none(params.get("expr") or tp.get("expr")),
            agg_time_dimension=_str_or_none(params.get("agg_time_dimension"))
            or _default_time(models.get(sm_name)),
        )
    measure_ref = _mapping(tp.get("measure"))
    if not measure_ref:
        measure_ref = _mapping(_mapping(tp.get("cumulative_type_params")).get("measure"))
    if not measure_ref:
        measure_ref = _mapping(_mapping(tp.get("conversion_type_params")).get("base_measure"))
    measure_name = _str_or_none(measure_ref.get("name"))
    if measure_name is None:
        return _Aggregation()
    for sm_name, sm in models.items():
        for measure in _items(sm.get("measures")):
            if measure.get("name") == measure_name:
                return _Aggregation(
                    semantic_model=sm_name,
                    agg=_str_or_none(measure.get("agg")),
                    expr=_str_or_none(measure.get("expr")) or measure_name,
                    agg_time_dimension=_str_or_none(measure.get("agg_time_dimension"))
                    or _default_time(sm),
                    filter=_filter_text(measure_ref.get("filter")),
                )
    return _Aggregation()


def _input_metrics(metric: Mapping[str, Any]) -> tuple[str, ...]:
    tp = _mapping(metric.get("type_params"))
    kind = str(metric.get("type") or "").lower()
    if kind == "ratio":
        names = [_mapping(tp.get(k)).get("name") for k in ("numerator", "denominator")]
    elif kind == "derived":
        names = [_mapping(m).get("name") for m in tp.get("metrics") or ()]
    else:
        names = []
    return tuple(str(n) for n in names if n)


# --- group-by derivation -----------------------------------------------------------


class _JoinGraph:
    """Which semantic models hold each entity as a join target."""

    def __init__(self, models: Mapping[str, Mapping[str, Any]]) -> None:
        self.models = models
        self.targets: dict[str, list[str]] = {}
        for name, sm in models.items():
            for entity in _items(sm.get("entities")):
                if entity.get("type") in JOIN_TARGET_ENTITY_TYPES:
                    self.targets.setdefault(str(entity["name"]), []).append(name)

    def entities(self, sm_name: str) -> list[str]:
        return [str(e["name"]) for e in _items(self.models[sm_name].get("entities"))]


class _GroupByResolver:
    def __init__(
        self,
        project: str,
        metrics: Mapping[str, Mapping[str, Any]],
        models: Mapping[str, Mapping[str, Any]],
        graph: _JoinGraph,
    ) -> None:
        self.project = project
        self.metrics = metrics
        self.models = models
        self.graph = graph
        self._cache: dict[str, dict[str, GroupByRecord]] = {}

    def for_metric(self, name: str) -> list[GroupByRecord]:
        return list(self._resolve(name, frozenset()).values())

    def _resolve(self, name: str, seen: frozenset[str]) -> dict[str, GroupByRecord]:
        if name in self._cache:
            return self._cache[name]
        metric = self.metrics.get(name)
        if metric is None or name in seen:
            return {}
        inputs = _input_metrics(metric)
        if inputs:
            sets = [self._resolve(i, seen | {name}) for i in inputs]
            common = set.intersection(*(set(s) for s in sets)) if sets else set()
            first = sets[0] if sets else {}
            result = {gb: _with_metric(first[gb], name) for gb in sorted(common) if gb in first}
        else:
            base = _aggregation(metric, self.models)
            result = (
                self._from_model(name, base.semantic_model, base.agg_time_dimension)
                if base.semantic_model in self.models
                else {}
            )
        self._cache[name] = result
        return result

    def _from_model(
        self, metric: str, sm_name: str | None, agg_time: str | None
    ) -> dict[str, GroupByRecord]:
        assert sm_name is not None
        out: dict[str, GroupByRecord] = {}

        def add(record: GroupByRecord) -> None:
            out.setdefault(record.group_by, record)

        sm = self.models[sm_name]
        if agg_time:
            dim = _dimension(sm, agg_time)
            add(
                GroupByRecord(
                    project=self.project,
                    metric_name=metric,
                    group_by=METRIC_TIME,
                    group_by_type="time_dimension",
                    semantic_model=sm_name,
                    dimension_name=agg_time,
                    entity_path=(),
                    time_granularity=_time_granularity(dim) if dim else None,
                    description=f"Event time for metrics ({sm_name}.{agg_time}).",
                )
            )
        for entity in self.graph.entities(sm_name):
            add(
                GroupByRecord(
                    project=self.project,
                    metric_name=metric,
                    group_by=entity,
                    group_by_type="entity",
                    semantic_model=sm_name,
                    dimension_name=None,
                    entity_path=(entity,),
                    time_granularity=None,
                    description=_entity_description(sm, entity),
                )
            )
        primary = _primary_entity(sm)
        if primary:
            self._add_dims(add, metric, sm_name, (primary,))
        for entity in self.graph.entities(sm_name):
            for target in self.graph.targets.get(entity, ()):
                if target == sm_name:
                    continue
                self._add_dims(add, metric, target, (entity,))
                for second in self.graph.entities(target):
                    if second == entity:
                        continue
                    for far in self.graph.targets.get(second, ()):
                        if far in (target, sm_name):
                            continue
                        self._add_dims(add, metric, far, (entity, second))
        return out

    def _add_dims(
        self,
        add: Any,
        metric: str,
        sm_name: str,
        path: tuple[str, ...],
    ) -> None:
        for dim in _items(self.models[sm_name].get("dimensions")):
            kind = str(dim.get("type") or "").lower()
            add(
                GroupByRecord(
                    project=self.project,
                    metric_name=metric,
                    group_by="__".join((*path, str(dim["name"]))),
                    group_by_type="time_dimension" if kind == "time" else "dimension",
                    semantic_model=sm_name,
                    dimension_name=str(dim["name"]),
                    entity_path=path,
                    time_granularity=_time_granularity(dim),
                    description=str(dim.get("description") or ""),
                )
            )


def _with_metric(record: GroupByRecord, metric: str) -> GroupByRecord:
    return GroupByRecord(**{**vars(record), "metric_name": metric})


# --- saved queries -----------------------------------------------------------------


def _saved_query(project: str, sq: Mapping[str, Any], info: Mapping[str, Any]) -> SavedQueryRecord:
    params = _mapping(sq.get("query_params"))
    limit = params.get("limit")
    return SavedQueryRecord(
        project=project,
        name=str(sq["name"]),
        unique_id=info.get("unique_id"),
        label=_str_or_none(sq.get("label")),
        description=str(sq.get("description") or ""),
        metrics=tuple(str(m) for m in params.get("metrics") or ()),
        group_by=tuple(str(g) for g in params.get("group_by") or ()),
        where_filters=_where_templates(params.get("where")),
        order_by=tuple(str(o) for o in params.get("order_by") or ()),
        query_limit=int(limit) if isinstance(limit, int) else None,
        exports=tuple(_mapping(e) for e in sq.get("exports") or () if isinstance(e, dict)),
    )


# --- internals ---------------------------------------------------------------------


def _manifest_index(manifest: Manifest | None) -> dict[str, dict[str, dict[str, Any]]]:
    """name -> {unique_id, model_id, meta} for semantic models, metrics, saved queries."""
    out: dict[str, dict[str, dict[str, Any]]] = {
        "semantic_model": {},
        "metric": {},
        "saved_query": {},
    }
    if manifest is None:
        return out
    for key, kind in (
        ("semantic_models", "semantic_model"),
        ("metrics", "metric"),
        ("saved_queries", "saved_query"),
    ):
        nodes = manifest.raw.get(key)
        if not isinstance(nodes, dict):
            continue
        for unique_id, node in nodes.items():
            if not isinstance(node, dict) or not node.get("name"):
                continue
            depends = [
                str(n)
                for n in _mapping(node.get("depends_on")).get("nodes") or ()
                if str(n).startswith("model.")
            ]
            out[kind].setdefault(
                str(node["name"]),
                {
                    "unique_id": str(unique_id),
                    "model_id": depends[0] if kind == "semantic_model" and depends else None,
                    "meta": _meta(node),
                },
            )
    return out


def _primary_entity(sm: Mapping[str, Any]) -> str | None:
    explicit = _str_or_none(sm.get("primary_entity"))
    if explicit:
        return explicit
    for entity in _items(sm.get("entities")):
        if entity.get("type") == "primary":
            return str(entity["name"])
    return None


def _default_time(sm: Mapping[str, Any] | None) -> str | None:
    if sm is None:
        return None
    return _str_or_none(_mapping(sm.get("defaults")).get("agg_time_dimension"))


def _dimension(sm: Mapping[str, Any], name: str) -> Mapping[str, Any] | None:
    for dim in _items(sm.get("dimensions")):
        if dim.get("name") == name:
            return dim
    return None


def _entity_description(sm: Mapping[str, Any], name: str) -> str:
    for entity in _items(sm.get("entities")):
        if entity.get("name") == name:
            return str(entity.get("description") or "")
    return ""


def _time_granularity(dim: Mapping[str, Any]) -> str | None:
    if str(dim.get("type") or "").lower() != "time":
        return None
    return _str_or_none(_mapping(dim.get("type_params")).get("time_granularity"))


def _filter_text(value: Any) -> str | None:
    templates = _where_templates(value)
    return " AND ".join(f"({t})" if len(templates) > 1 else t for t in templates) or None


def _where_templates(value: Any) -> tuple[str, ...]:
    filters = _mapping(value).get("where_filters") or ()
    return tuple(
        str(f["where_sql_template"])
        for f in filters
        if isinstance(f, dict) and f.get("where_sql_template")
    )


def _meta(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    for candidate in (_mapping(obj.get("config")).get("meta"), obj.get("meta")):
        if isinstance(candidate, dict) and candidate:
            return candidate
    return {}


def _items(value: Any) -> Iterable[Mapping[str, Any]]:
    seq: Sequence[Any] = value if isinstance(value, list) else ()
    return [v for v in seq if isinstance(v, dict) and v.get("name")]


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _str_or_none(value: Any) -> str | None:
    return None if value is None or value == "" else str(value)


def _norm(relation: str) -> str:
    return relation.replace("`", "").replace('"', "").lower()
