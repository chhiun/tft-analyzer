from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.cache.redis_cache import close_redis_cache
from app.db.init_db import init_db
from app.db.session import engine


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await init_db()
    try:
        yield
    finally:
        await close_redis_cache()
        await engine.dispose()


app = FastAPI(
    title="TFT Analyzer API",
    description="Personal Teamfight Tactics match analytics and post-game review API",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(router)
