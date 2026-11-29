from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.api.harness import router as harness_router
from app.api.models import router as model_router
from app.api.platform import router as platform_router
from app.api.streaming import ChatStreamingResponse, event_stream
from app.api.tasks import router as tasks_router
from app.db.async_engine import verify_connection
from app.db.lifecycle import database_lifespan
from app.observability import Observability
from app.runtime.configured import ConfiguredNanobotRuntime
from app.services.chat import ChatRun, prepare_chat, recover_interrupted
from app.services.credentials import CredentialVault
from app.settings import Settings, load_project_environment

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@asynccontextmanager
async def lifespan(app: FastAPI):
    import nanobot  # Verify the real SDK is installed, without starting a provider.
    from nanobot.config.home import set_home_path

    load_project_environment()
    settings = Settings()
    app.state.settings = settings
    app.state.signing_key = settings.signing_key()
    app.state.credential_vault = CredentialVault(settings)
    set_home_path(settings.data_dir / "nanobot")
    observation = Observability(settings, key=app.state.signing_key)
    app.state.observability = observation
    try:
        async with database_lifespan(app) as database_secrets:
            if app.state.db_sessions is not None:
                await recover_interrupted(app.state.db_sessions, settings.data_dir)
            app.state.runtime = ConfiguredNanobotRuntime(
                settings.data_dir,
                database_secrets | {app.state.signing_key},
                observability=observation,
                harness=settings.harness,
            )
            app.state.sdk_version = nanobot.__version__
            yield
    finally:
        await observation.aclose()


app = FastAPI(
    title="AgentCore",
    version="0.1.0",
    lifespan=lifespan,
)


app.include_router(platform_router)
app.include_router(model_router)
app.include_router(harness_router)
app.include_router(tasks_router)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, exception):
    # Pydantic's default HTTP response repeats submitted passwords/tokens in `input`.
    return JSONResponse(
        status_code=422,
        content={
            "detail": [
                {
                    "loc": list(error["loc"]),
                    "type": error["type"],
                    "msg": "Invalid value",
                }
                for error in exception.errors()
            ]
        },
    )


@app.exception_handler(IntegrityError)
async def integrity_error(_request, _exception):
    return JSONResponse(
        status_code=409, content={"detail": "Conflicting name or referenced resource"}
    )


@app.exception_handler(SQLAlchemyError)
async def database_error(_request, _exception):
    return JSONResponse(
        status_code=503, content={"detail": "Database operation failed"}
    )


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
async def database_health(request: Request):
    engine = getattr(request.app.state, "db_engine", None)
    if engine is None:
        raise HTTPException(status_code=503, detail="Database is not configured")
    try:
        await verify_connection(engine)
    except Exception:  # noqa: BLE001 - Do not expose MySQL exceptions or credentials.
        raise HTTPException(status_code=503, detail="Database is unavailable") from None
    return {"status": "ok", "database": "agentcore"}


@app.post("/api/v1/chat")
async def chat(
    prepared: Annotated[ChatRun, Depends(prepare_chat)],
):
    try:
        return await prepared.run()
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="Agent execution failed",
        ) from exc


@app.post("/api/v1/chat/stream", response_class=ChatStreamingResponse)
async def chat_stream(prepared: Annotated[ChatRun, Depends(prepare_chat)]):
    return ChatStreamingResponse(
        event_stream(prepared, prepared.request), on_close=prepared.close
    )


FRONTEND = PROJECT_ROOT / "frontend"


@app.get("/chat", include_in_schema=False)
async def chat_page():
    return RedirectResponse("/app/workbench")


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
