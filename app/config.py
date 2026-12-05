"""Central settings, loaded from environment variables / .env."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Admin connection: used for schema introspection and for the RAG knowledge base.
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/shop"
    # Read-only connection: the ONLY connection that executes LLM-generated SQL.
    readonly_database_url: str = (
        "postgresql+psycopg://analyst_ro:analyst_ro_dev_password@localhost:5432/shop"
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    embedding_provider: str = "gemini"  # "gemini" | "hash" (hash = offline/test only)
    embedding_model: str = "gemini-embedding-001"
    embedding_dim: int = 768  # must match vector(768) in db/init/01_schema.sql

    statement_timeout_ms: int = 5000
    max_rows: int = 200            # hard cap on rows returned to the caller
    max_sql_retries: int = 2       # pipeline: extra generation attempts after the first
    max_agent_steps: int = 8       # agent: max LLM turns per question

    schema_refresh_interval_s: int = 300   # background schema check; 0 disables
    history_context_turns: int = 4         # previous turns shown to the follow-up rewriter

    retrieval_top_tables: int = 6
    retrieval_top_glossary: int = 3
    retrieval_top_examples: int = 3


@lru_cache
def get_settings() -> Settings:
    return Settings()
