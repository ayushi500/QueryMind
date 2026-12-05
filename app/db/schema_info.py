"""Introspect the database: tables, columns, keys, comments and low-cardinality values.

This metadata feeds (1) the full-schema prompt used by the baseline, (2) the RAG index, and
(3) the agent's describe_table tool.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from sqlalchemy import Engine, text

from app.sql.policy import BLOCKED_COLUMNS


@dataclass
class ForeignKey:
    column: str
    ref_table: str
    ref_column: str


@dataclass
class ColumnInfo:
    name: str
    data_type: str
    nullable: bool
    comment: str | None = None
    sample_values: list[str] = field(default_factory=list)  # only for low-cardinality text columns


@dataclass
class TableInfo:
    name: str
    comment: str | None
    columns: list[ColumnInfo]
    primary_key: list[str]
    foreign_keys: list[ForeignKey]

    def visible_columns(self) -> list[ColumnInfo]:
        hidden = BLOCKED_COLUMNS.get(self.name, set())
        return [c for c in self.columns if c.name not in hidden]


_COLUMNS_SQL = text(
    """
    SELECT c.table_name, c.column_name, c.data_type, c.is_nullable,
           col_description(format('%I.%I', c.table_schema, c.table_name)::regclass, c.ordinal_position) AS comment
    FROM information_schema.columns c
    JOIN information_schema.tables t
      ON t.table_schema = c.table_schema AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'
    WHERE c.table_schema = :schema
    ORDER BY c.table_name, c.ordinal_position
    """
)
_TABLE_COMMENTS_SQL = text(
    """
    SELECT c.relname, obj_description(c.oid) FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = :schema AND c.relkind = 'r'
    """
)
_PK_SQL = text(
    """
    SELECT tc.table_name, kcu.column_name
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
    WHERE tc.constraint_type = 'PRIMARY KEY' AND tc.table_schema = :schema
    ORDER BY tc.table_name, kcu.ordinal_position
    """
)
_FK_SQL = text(
    """
    SELECT tc.table_name, kcu.column_name, ccu.table_name AS ref_table, ccu.column_name AS ref_column
    FROM information_schema.table_constraints tc
    JOIN information_schema.key_column_usage kcu
      ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
    JOIN information_schema.constraint_column_usage ccu
      ON ccu.constraint_name = tc.constraint_name AND ccu.table_schema = tc.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY' AND tc.table_schema = :schema
    ORDER BY tc.table_name, kcu.column_name
    """
)

MAX_DISTINCT_FOR_SAMPLES = 12


def load_schema(engine: Engine, schema: str = "public", with_samples: bool = True) -> dict[str, TableInfo]:
    with engine.connect() as conn:
        params = {"schema": schema}
        comments = {r[0]: r[1] for r in conn.execute(_TABLE_COMMENTS_SQL, params)}
        tables: dict[str, TableInfo] = {}
        for tname, cname, dtype, nullable, ccomment in conn.execute(_COLUMNS_SQL, params):
            t = tables.setdefault(tname, TableInfo(tname, comments.get(tname), [], [], []))
            t.columns.append(ColumnInfo(cname, dtype, nullable == "YES", ccomment))
        for tname, cname in conn.execute(_PK_SQL, params):
            if tname in tables:
                tables[tname].primary_key.append(cname)
        for tname, cname, ref_t, ref_c in conn.execute(_FK_SQL, params):
            if tname in tables:
                tables[tname].foreign_keys.append(ForeignKey(cname, ref_t, ref_c))

        if with_samples:
            for t in tables.values():
                hidden = BLOCKED_COLUMNS.get(t.name, set())
                for col in t.columns:
                    if col.name in hidden or col.data_type not in ("text", "character varying"):
                        continue
                    # identifiers come from information_schema, not from user input
                    q = f'SELECT DISTINCT "{col.name}" FROM "{t.name}" WHERE "{col.name}" IS NOT NULL LIMIT {MAX_DISTINCT_FOR_SAMPLES + 1}'
                    vals = [str(r[0]) for r in conn.execute(text(q))]
                    if len(vals) <= MAX_DISTINCT_FOR_SAMPLES:
                        col.sample_values = sorted(vals)
    return tables


def render_table(t: TableInfo) -> str:
    """Compact, LLM-friendly description of one table (blocked columns are hidden)."""
    fk_by_col = {fk.column: fk for fk in t.foreign_keys}
    lines = [f"TABLE {t.name}" + (f" -- {t.comment}" if t.comment else "")]
    for c in t.visible_columns():
        tags = []
        if c.name in t.primary_key:
            tags.append("PK")
        if c.name in fk_by_col:
            fk = fk_by_col[c.name]
            tags.append(f"FK -> {fk.ref_table}.{fk.ref_column}")
        extra = f" [{', '.join(tags)}]" if tags else ""
        vals = f" values: {', '.join(c.sample_values)}" if c.sample_values else ""
        note = f" -- {c.comment}" if c.comment else ""
        lines.append(f"  {c.name} {c.data_type}{extra}{vals}{note}")
    return "\n".join(lines)


def render_schema(tables: dict[str, TableInfo], names: list[str] | None = None) -> str:
    selected = [tables[n] for n in (names or sorted(tables)) if n in tables]
    return "\n\n".join(render_table(t) for t in selected)


def column_types(t: TableInfo) -> dict[str, str]:
    """{column: data_type}; stored in the knowledge base so a refresh can say WHICH columns changed."""
    return {c.name: c.data_type for c in t.columns}


def fingerprint(t: TableInfo) -> str:
    """Hash of everything structural about a table (comments, columns, types, nullability, keys).

    Sample values are excluded on purpose: data changes must not look like schema changes.
    """
    payload = {
        "comment": t.comment,
        "columns": [(c.name, c.data_type, c.nullable, c.comment) for c in t.columns],
        "pk": t.primary_key,
        "fk": sorted((f.column, f.ref_table, f.ref_column) for f in t.foreign_keys),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def schema_doc_meta(t: TableInfo) -> dict:
    return {
        "table": t.name,
        "references": sorted({fk.ref_table for fk in t.foreign_keys}),
        "fingerprint": fingerprint(t),
        "columns": column_types(t),
    }
