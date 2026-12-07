import asyncio
import hmac
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.base import RequestResponseEndpoint

from app.compat import dashboard_header
from app.config import Settings, get_settings
from app.github.client import GitHubFetcher
from app.schemas import ModelProfile, PRSource, ReviewBundle, ReviewNotice, ReviewResult
from app.storage.api import router as storage_router
from app.storage.db import ReviewStore
from app.storage.replay import FIXTURE_IDS, load_fixture, replay_review_id
from app.webhooks.github import DeliveryCache, router
from app.workers.tasks import ReviewWorker


def create_app(settings: Settings | None = None, worker: ReviewWorker | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as stack:
            store = None
            if settings.storage_enabled:
                store = ReviewStore(settings.database_url)
                stack.push_async_callback(store.close)
                await store.open()
                if settings.demo_replay_mode and settings.app_env != "prod":
                    for identity in FIXTURE_IDS:
                        await store.save(
                            load_fixture(identity).result,
                            "replay",
                            replay_review_id(identity, "demo:local"),
                            owner_user_id="demo:local",
                        )
            app.state.store = store
            client = await stack.enter_async_context(
                httpx.AsyncClient(
                    base_url=settings.github_api_url,
                    timeout=30,
                    headers={
                        "Accept": "application/vnd.github+json",
                        "X-GitHub-Api-Version": "2022-11-28",
                    },
                )
            )
            from app.github.pr_publisher import PRPublisher

            github = GitHubFetcher(settings, client)
            publisher = PRPublisher(github, enabled=settings.github_publish_enabled)

            async def notify_review_notice(notice: ReviewNotice) -> None:
                try:
                    await publisher.publish_notice(notice)
                except Exception:
                    logging.getLogger(__name__).error(
                        "Could not publish review status for delivery %s",
                        notice.context.delivery_id,
                    )

            app.state.notify_review_notice = (
                notify_review_notice
                if settings.github_publish_enabled and not settings.demo_replay_mode
                else None
            )
            if worker is None:
                from app.pipeline.stage0 import Stage0

                stage0 = Stage0(settings)
                processor: Callable[[PRSource], Awaitable[ReviewBundle | ReviewResult]] = stage0.run
                llm_http = await stack.enter_async_context(httpx.AsyncClient())
                if settings.review_enabled and not settings.demo_replay_mode:
                    from app.agents.orchestrator import ReviewOrchestrator
                    from app.llm.vllm_client import VLLMClient

                    orchestrator = ReviewOrchestrator(
                        stage0,
                        VLLMClient(settings, llm_http),
                        publisher,
                    )
                    processor = orchestrator.run
                app.state.worker = ReviewWorker(
                    github,
                    processor,
                    queue_size=settings.worker_queue_size,
                    count=settings.worker_count,
                )
            if store is not None:

                async def persist(result: ReviewBundle | ReviewResult) -> None:
                    if isinstance(result, ReviewResult):
                        profile: ModelProfile = "lora_8b" if settings.lora_enabled else "base_8b"
                        await store.save(result, profile)

                app.state.worker.on_result = persist
            await app.state.worker.start()
            try:
                yield
            finally:
                await app.state.worker.close()

    app = FastAPI(title="TriageLens API", lifespan=lifespan)
    app.state.settings = settings
    app.state.deliveries = DeliveryCache(
        settings.delivery_ttl_seconds, settings.delivery_cache_size
    )
    app.state.worker = worker
    app.state.store = None
    app.state.live_review_semaphore = asyncio.Semaphore(1)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def protect_dashboard(request: Request, call_next: RequestResponseEndpoint) -> Response:
        key = settings.dashboard_api_key.get_secret_value()
        if request.url.path.startswith("/api/"):
            if len(key) < 32:
                return JSONResponse(
                    {"detail": "Dashboard gateway authentication is not configured"},
                    status_code=503,
                    headers={"Cache-Control": "private, no-store"},
                )
            if not hmac.compare_digest(
                dashboard_header(request.headers, "Key").encode(), key.encode()
            ):
                return JSONResponse(
                    {"detail": "Authentication required"},
                    status_code=401,
                    headers={"Cache-Control": "private, no-store"},
                )
            if not dashboard_header(request.headers, "User").strip():
                return JSONResponse(
                    {"detail": "User identity required"},
                    status_code=401,
                    headers={"Cache-Control": "private, no-store"},
                )
            response = await call_next(request)
            response.headers["Cache-Control"] = "private, no-store"
            return response
        return await call_next(request)

    app.include_router(router)
    app.include_router(storage_router)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
