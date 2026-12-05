"""Automatic schema refresh: keep the schema knowledge base (and the running app) in sync with PostgreSQL.

How it detects change: every table gets a fingerprint (hash of columns, types, comments and keys) that is stored
in the metadata of its knowledge-base document. Comparing the live database with the stored fingerprints gives:
  added tables, removed tables, and changed tables (with the exact columns added / removed / retyped).
Only added and changed tables are re-embedded, so a refresh after a small migration is cheap.

It also swaps the new schema into the running app, so a table created five minutes ago becomes queryable
(the validator's allow-list comes from the live schema) without a restart.

CLI:  python -m app.rag.schema_sync --check     (report only)
      python -m app.rag.schema_sync             (apply to the knowledge base)
"""
from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from sqlalchemy import Engine, text

from app.db.connection import admin_engine
from app.db.schema_info import TableInfo, column_types, fingerprint, load_schema, render_table, schema_doc_meta
from app.rag import store

log = logging.getLogger(__name__)


@dataclass
class TableChange:
    table: str
    added_columns: list[str] = field(default_factory=list)
    removed_columns: list[str] = field(default_factory=list)
    retyped_columns: list[str] = field(default_factory=list)
    other: bool = False  # comment / key / nullability changed

    def describe(self) -> str:
        parts = [f"+{c}" for c in self.added_columns] + [f"-{c}" for c in self.removed_columns]
        parts += [f"~{c}" for c in self.retyped_columns]
        if self.other and not parts:
            parts.append("comment/keys changed")
        return f"{self.table}: " + ", ".join(parts)


@dataclass
class SchemaDiff:
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    changed: list[TableChange] = field(default_factory=list)

    @property
    def in_sync(self) -> bool:
        return not (self.added or self.removed or self.changed)

    def to_dict(self) -> dict:
        return {
            "in_sync": self.in_sync,
            "added": self.added,
            "removed": self.removed,
            "changed": [c.describe() for c in self.changed],
        }


def stored_state(engine: Engine) -> dict[str, dict]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT name, meta FROM kb.documents WHERE kind = 'schema'")).all()
    return {r[0]: {"fingerprint": (r[1] or {}).get("fingerprint"), "columns": (r[1] or {}).get("columns", {})} for r in rows}


def compute_diff(current: dict[str, TableInfo], stored: dict[str, dict]) -> SchemaDiff:
    diff = SchemaDiff(
        added=sorted(set(current) - set(stored)),
        removed=sorted(set(stored) - set(current)),
    )
    for name in sorted(set(current) & set(stored)):
        t = current[name]
        if fingerprint(t) == stored[name]["fingerprint"]:
            continue
        old, new = stored[name]["columns"], column_types(t)
        diff.changed.append(
            TableChange(
                table=name,
                added_columns=sorted(set(new) - set(old)),
                removed_columns=sorted(set(old) - set(new)),
                retyped_columns=sorted(c for c in set(new) & set(old) if new[c] != old[c]),
                other=True,
            )
        )
    return diff


def check(engine: Engine | None = None) -> SchemaDiff:
    """Cheap, read-only: compare the live database with the knowledge base. No embedding calls."""
    engine = engine or admin_engine()
    return compute_diff(load_schema(engine, with_samples=False), stored_state(engine))


def apply_diff(engine: Engine, full_schema: dict[str, TableInfo], diff: SchemaDiff, embedder) -> None:
    """Embed and write only what changed; delete what disappeared."""
    to_write = diff.added + [c.table for c in diff.changed]
    store.delete_schema_docs(engine, diff.removed + [c.table for c in diff.changed])
    if to_write:
        docs = [("schema", n, render_table(full_schema[n]), schema_doc_meta(full_schema[n])) for n in to_write]
        vectors = embedder.embed_documents([f"{name}\n{content}" for _, name, content, _ in docs])
        store.insert_docs(engine, [(k, n, c, m, v) for (k, n, c, m), v in zip(docs, vectors)])


def refresh_context(ctx, embedder=None, engine: Engine | None = None) -> SchemaDiff:
    """Detect schema changes, update the knowledge base, and swap the new schema into the running app."""
    engine = engine or admin_engine()
    light = load_schema(engine, with_samples=False)
    diff = compute_diff(light, stored_state(engine))
    app_stale = {n: fingerprint(t) for n, t in ctx.schema.items()} != {n: fingerprint(t) for n, t in light.items()}

    if not diff.in_sync or app_stale:
        full = load_schema(engine, with_samples=True)
        if not diff.in_sync:
            if embedder is None and (diff.added or diff.changed):
                from app.rag.embeddings import get_embedder

                embedder = get_embedder(ctx.settings)
            apply_diff(engine, full, diff, embedder)
        # swap whole objects (atomic attribute assignment) so concurrent requests never see a half-updated schema
        ctx.schema = full
        ctx.allowed_tables = set(full)
        if ctx.retriever is not None:
            ctx.retriever.schema = full
        log.info("schema refreshed: %s", diff.to_dict())

    ctx.last_schema_sync = {"at": datetime.now(timezone.utc).isoformat(), **diff.to_dict()}
    return diff


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="only report differences")
    args = ap.parse_args()
    engine = admin_engine()
    diff = check(engine)
    print("Schema is in sync with the knowledge base." if diff.in_sync else "Differences:")
    for t in diff.added:
        print(f"  + new table: {t}")
    for t in diff.removed:
        print(f"  - dropped table: {t}")
    for c in diff.changed:
        print(f"  ~ {c.describe()}")
    if args.check or diff.in_sync:
        return
    from app.rag.embeddings import get_embedder

    apply_diff(engine, load_schema(engine, with_samples=True), diff, get_embedder())
    print("Knowledge base updated (only the tables above were re-embedded).")


if __name__ == "__main__":
    main()
