"""Quant Lab FastAPI application entry point and static asset server."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import os

from fastapi import FastAPI
from fastapi import HTTPException
from fastapi import Request
from fastapi.responses import FileResponse
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from config_store import load_local_env
from pods_store import LedgerReadError
from web import state as st
from web.routers import auth
from web.routers import backtest
from web.routers import desk
from web.routers import platform
from web.routers import pods
from web.routers import strategies

@asynccontextmanager
async def lifespan(_app: FastAPI):
    from web.desk_history import history_loop
    from web.exit_compare import loop as exit_loop
    exit_task = asyncio.create_task(exit_loop(st.ROOT_DIR))
    history_task = asyncio.create_task(history_loop(st.ROOT_DIR))
    shadow_task = asyncio.create_task(platform.shadow_loop())
    funding_task: asyncio.Task | None = None
    if os.getenv("QUANT_LAB_DISABLE_FUNDING_SYNC", "").strip().lower() not in ("1", "true", "yes"):
        funding_task = asyncio.create_task(desk.funding_sync_loop())
    try:
        yield
    finally:
        exit_task.cancel()
        history_task.cancel()
        shadow_task.cancel()
        await asyncio.gather(shadow_task, history_task, exit_task, return_exceptions=True)
        if funding_task is not None:
            funding_task.cancel()
            try:
                await funding_task
            except asyncio.CancelledError:
                pass


app = FastAPI(title="Quant Lab Workbench", version="0.2.0", lifespan=lifespan)
st.init_runtime()


@app.exception_handler(LedgerReadError)
async def ledger_error(_request: Request, exc: LedgerReadError):
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    if not path.startswith("/api/") or path in st.PUBLIC_AUTH_PATHS:
        return await call_next(request)
    user = st.resolve_request_user(request)
    if user is None:
        return JSONResponse(status_code=401, content={"detail": "未登录或会话已过期，请先登录"})
    request.state.user = user
    return await call_next(request)


@app.get("/")
def serve_index() -> FileResponse:
    if not st.UI_PATH.exists():
        raise HTTPException(status_code=404, detail="UI index.html not found")
    return FileResponse(st.UI_PATH, headers={"Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache"})


app.mount("/static", StaticFiles(directory=str(st.ROOT_DIR / "ui")), name="static")
app.include_router(auth.router)
app.include_router(strategies.router)
app.include_router(pods.router)
app.include_router(desk.router)
app.include_router(platform.router)
app.include_router(backtest.router)


def main() -> None:
    load_local_env(override=False)
    host = os.getenv("QUANT_LAB_HOST", "127.0.0.1").strip() or "127.0.0.1"
    port = int(os.getenv("QUANT_LAB_PORT", "8001"))
    reload_enabled = os.getenv("QUANT_LAB_RELOAD", "1").strip().lower() not in ("0", "false", "no")
    uvicorn.run(
        "app:app",
        host=host,
        port=port,
        log_level="info",
        reload=reload_enabled,
        reload_dirs=[str(st.ROOT_DIR)] if reload_enabled else None,
        reload_includes=["*.py"] if reload_enabled else None,
        reload_excludes=(
            [
                "state/*",
                "logs/*",
                "data/*",
                "output/*",
                ".venv/*",
                "*.json",
                "*.csv",
                "*.log",
            ]
            if reload_enabled
            else None
        ),
    )


if __name__ == "__main__":
    main()
