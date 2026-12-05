"""FastAPI entry point.  Run:  uvicorn app.main:app --reload   then open http://localhost:8000/docs"""
import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import history
from app.api.routes import router
from app.config import get_settings
from app.rag import schema_sync

log = logging.getLogger(__name__)
STATIC_DIR = Path(__file__).parent / "static"


async def _schema_watcher(app: FastAPI, interval: int) -> None:
    """Background task: every `interval` seconds, pick up schema changes (new/changed/dropped tables)."""
    while True:
        await asyncio.sleep(interval)
        ctx = getattr(app.state, "ctx", None)
        if ctx is None:
            continue
        try:
            diff = await asyncio.to_thread(schema_sync.refresh_context, ctx)
            if not diff.in_sync:
                log.info("schema watcher applied changes: %s", diff.to_dict())
        except Exception as e:  # a failed check must never stop the watcher
            log.warning("schema watcher error: %s", e)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        history.ensure_schema()
    except Exception as e:
        log.warning("could not prepare history tables (is the database up?): %s", e)
    interval = get_settings().schema_refresh_interval_s
    task = asyncio.create_task(_schema_watcher(app, interval)) if interval > 0 else None
    yield
    if task:
        task.cancel()


app = FastAPI(
    title="AI Data Analyst - Text-to-SQL Agent",
    description="Ask questions in English; the agent retrieves schema context, writes SQL, validates it, runs it read-only and explains the result.",
    version="1.1.0",
    lifespan=lifespan,
)
app.include_router(router)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/", include_in_schema=False)
def root():
    """The UI: a single HTML file with vanilla JS (no build step). API docs stay at /docs."""
    return FileResponse(STATIC_DIR / "index.html")
