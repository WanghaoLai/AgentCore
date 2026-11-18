import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID, uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.api.streaming import ChatStreamingResponse, event_stream
from app.db.engine import verify_connection
from app.db.lifecycle import database_lifespan
from app.runtime.adapters.nanobot import (
    NanobotRuntimeAdapter,
)
from app.runtime.privacy import credential_values
from app.runtime.types import RunRequest

PROJECT_ROOT = Path(__file__).resolve().parents[2]

WORKSPACE = PROJECT_ROOT / ".local" / "workspace"


@asynccontextmanager
async def lifespan(app: FastAPI):
    from nanobot import Nanobot
    from nanobot.config.loader import load_config, resolve_config_env_vars

    config = resolve_config_env_vars(load_config())
    secrets = credential_values(config.model_dump()) | credential_values(
        dict(os.environ)
    )

    WORKSPACE.mkdir(parents=True, exist_ok=True)

    async with (
        database_lifespan(app) as database_secrets,
        Nanobot.from_config(workspace=WORKSPACE) as bot,
    ):
        app.state.runtime = NanobotRuntimeAdapter(
            bot, secrets=secrets | database_secrets
        )

        yield


app = FastAPI(
    title="AgentCore",
    version="0.1.0",
    lifespan=lifespan,
)


class ChatRequest(BaseModel):
    message: str = Field(
        min_length=1,
        max_length=20000,
    )

    session_id: UUID | None = None


@app.get("/")
async def root():

    return {
        "name": "AgentCore",
        "version": "0.1.0",
    }


@app.get("/health")
async def health():

    return {"status": "ok"}


@app.get("/health/db")
def database_health(request: Request):
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    try:
        verify_connection(engine)
    except Exception:  # noqa: BLE001 - Do not expose MySQL exceptions or credentials.
        raise HTTPException(status_code=503, detail="Database is unavailable") from None
    return {"status": "ok", "database": "agentcore"}


@app.post("/api/v1/chat")
async def chat(
    payload: ChatRequest,
    request: Request,
):

    session_id = str(payload.session_id or uuid4())

    try:
        result = await request.app.state.runtime.run(
            RunRequest(
                message=payload.message,
                session_id=session_id,
            )
        )

        return result

    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Agent execution failed",
        ) from exc


@app.post("/api/v1/chat/stream", response_class=ChatStreamingResponse)
async def chat_stream(payload: ChatRequest, request: Request):
    run = RunRequest(
        message=payload.message,
        session_id=str(payload.session_id or uuid4()),
    )
    return ChatStreamingResponse(event_stream(request.app.state.runtime, run))


FRONTEND = PROJECT_ROOT / "frontend"


@app.get("/chat", include_in_schema=False)
async def chat_page():
    return FileResponse(FRONTEND / "legacy.html")


@app.get("/app", include_in_schema=False)
async def frontend_redirect():
    return RedirectResponse("/app/")


@app.get("/app/{frontend_path:path}", include_in_schema=False)
async def frontend_app(frontend_path: str):
    dist = (FRONTEND / "dist").resolve()
    if not (dist / "index.html").is_file():
        raise HTTPException(status_code=503, detail="Frontend is not available")
    candidate = (dist / frontend_path).resolve()
    if not candidate.is_relative_to(dist) or any(
        part.startswith(".") for part in Path(frontend_path).parts
    ):
        raise HTTPException(status_code=404, detail="Not found")
    if candidate.is_file():
        return FileResponse(
            candidate,
            headers={
                "Cache-Control": "public, max-age=31536000, immutable"
                if frontend_path.startswith("assets/")
                else "no-cache",
            },
        )
    if frontend_path.startswith("assets/") or Path(frontend_path).suffix:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/assets", StaticFiles(directory=FRONTEND / "src"), name="assets")
