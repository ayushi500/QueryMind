"""Automatic schema refresh. These tests really CREATE / ALTER / DROP a table in the dev database."""
import pytest
from sqlalchemy import text

from app.db.connection import admin_engine
from app.db.schema_info import fingerprint, load_schema
from app.rag import schema_sync, store
from app.rag.embeddings import HashEmbedder
from app.sql.execution import run_query
from tests.conftest import requires_db
from tests.fakes import ScriptedLLM

TMP = "zz_sync_test"


class CountingEmbedder(HashEmbedder):
    def __init__(self):
        super().__init__(768)
        self.embedded: list[str] = []

    def embed_documents(self, texts):
        self.embedded.extend(texts)
        return super().embed_documents(texts)


def _exec(sql: str):
    with admin_engine().begin() as c:
        c.exec_driver_sql(sql)


def _kb_names():
    with admin_engine().connect() as c:
        return {r[0] for r in c.execute(text("SELECT name FROM kb.documents WHERE kind='schema'"))}


@requires_db
def test_fingerprint_ignores_sample_values_but_not_structure(kb_ready):
    with_s = load_schema(admin_engine(), with_samples=True)["orders"]
    without = load_schema(admin_engine(), with_samples=False)["orders"]
    assert fingerprint(with_s) == fingerprint(without)
    other = load_schema(admin_engine(), with_samples=False)["customers"]
    assert fingerprint(other) != fingerprint(without)


@requires_db
def test_refresh_detects_added_changed_removed_and_updates_running_app(make_ctx):
    ctx = make_ctx(ScriptedLLM([]))
    _exec(f"DROP TABLE IF EXISTS {TMP}")
    schema_sync.refresh_context(ctx, HashEmbedder())            # normalise (older KB docs had no fingerprints)
    assert schema_sync.check().in_sync

    try:
        # ---- added table ----
        _exec(f"CREATE TABLE {TMP} (id int primary key, note text)")
        _exec(f"COMMENT ON TABLE {TMP} IS 'Temporary table for the schema sync test.'")
        assert schema_sync.check().added == [TMP]               # check() is read-only ...
        assert TMP not in _kb_names()                           # ... so the KB is untouched
        emb = CountingEmbedder()
        diff = schema_sync.refresh_context(ctx, emb)
        assert diff.added == [TMP] and not diff.removed and not diff.changed
        assert len(emb.embedded) == 1                           # only the new table was embedded
        assert TMP in _kb_names() and TMP in ctx.allowed_tables and TMP in ctx.schema
        assert ctx.retriever.schema is ctx.schema
        # new table is immediately queryable through validator + read-only role (default privileges)
        assert run_query(f"SELECT id FROM {TMP}", ctx.allowed_tables, ctx.readonly_engine).row_count == 0

        # ---- unchanged: nothing re-embedded ----
        emb = CountingEmbedder()
        assert schema_sync.refresh_context(ctx, emb).in_sync and emb.embedded == []

        # ---- changed: new column + retyped column ----
        _exec(f"ALTER TABLE {TMP} ADD COLUMN extra int")
        _exec(f"ALTER TABLE {TMP} ALTER COLUMN note TYPE varchar(50)")
        emb = CountingEmbedder()
        diff = schema_sync.refresh_context(ctx, emb)
        assert [c.table for c in diff.changed] == [TMP] and len(emb.embedded) == 1
        change = diff.changed[0]
        assert change.added_columns == ["extra"] and change.retyped_columns == ["note"] and not change.removed_columns
        assert "+extra" in change.describe()
        assert "extra" in {c.name for c in ctx.schema[TMP].columns}

        # ---- removed ----
        _exec(f"DROP TABLE {TMP}")
        emb = CountingEmbedder()
        diff = schema_sync.refresh_context(ctx, emb)
        assert diff.removed == [TMP] and emb.embedded == []     # pure removal needs no embedding at all
        assert TMP not in _kb_names() and TMP not in ctx.allowed_tables
        assert ctx.last_schema_sync["in_sync"] is False
    finally:
        _exec(f"DROP TABLE IF EXISTS {TMP}")
        schema_sync.refresh_context(ctx, HashEmbedder())
    assert schema_sync.check().in_sync


@requires_db
def test_refreshed_table_is_found_by_retrieval(make_ctx):
    ctx = make_ctx(ScriptedLLM([]))
    schema_sync.refresh_context(ctx, HashEmbedder())
    try:
        _exec(f"CREATE TABLE {TMP} (id int primary key, glacier_penguin_count int)")
        _exec(f"COMMENT ON TABLE {TMP} IS 'Counts of glacier penguins observed per expedition.'")
        schema_sync.refresh_context(ctx, HashEmbedder())
        assert TMP in ctx.retriever.retrieve("how many glacier penguins were observed").table_names
    finally:
        _exec(f"DROP TABLE IF EXISTS {TMP}")
        schema_sync.refresh_context(ctx, HashEmbedder())
