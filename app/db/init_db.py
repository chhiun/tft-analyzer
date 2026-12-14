from app.db.models import Base
from app.db.session import engine


async def init_db() -> None:
    """Create all database tables defined on SQLAlchemy Base metadata if they do not exist."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
