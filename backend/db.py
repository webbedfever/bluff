"""
Database connection for Bluff.

DATABASE_URL selects the database:
- unset: a local SQLite file (backend/bluff.db) for development
- postgresql://... (Neon, Render, etc.): Postgres in production
"""

import os

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker


class Base(DeclarativeBase):
    pass


SessionLocal = sessionmaker(autoflush=False, expire_on_commit=False)

_engine = None


def database_url():
    url = os.getenv("DATABASE_URL", "").strip()

    # Tolerate common copy-paste extras from dashboards: psql 'postgresql://...'
    if url.lower().startswith("psql "):
        url = url[5:].strip()
    url = url.strip("'\"").strip()

    if not url:
        here = os.path.dirname(os.path.abspath(__file__))
        return f"sqlite:///{os.path.join(here, 'bluff.db')}"

    # Use the psycopg 3 driver for Postgres URLs.
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix):]

    return url


def init_db(url=None):
    """Connect to the database and create any missing tables."""

    global _engine

    url = url or database_url()
    is_sqlite = url.startswith("sqlite")

    options = {"pool_pre_ping": True}

    if is_sqlite:
        options["connect_args"] = {"check_same_thread": False, "timeout": 30}
    else:
        # Serverless Postgres (Neon) closes idle connections.
        options["pool_recycle"] = 300

    engine = create_engine(url, **options)

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    import models  # noqa: F401  registers the tables on Base.metadata

    Base.metadata.create_all(engine)
    SessionLocal.configure(bind=engine)
    _engine = engine
    return engine


def get_engine():
    return _engine


def get_db():
    """FastAPI dependency: one database session per request."""

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()