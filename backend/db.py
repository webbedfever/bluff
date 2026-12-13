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
        # More connections than requests allowed to run at once (concurrency.MAX_ACTIVE, 24),
        # with room for the background jobs. Neon's free plan allows about 100.
        options["pool_size"] = int(os.getenv("DB_POOL_SIZE", "10"))
        options["max_overflow"] = int(os.getenv("DB_MAX_OVERFLOW", "25"))
        options["pool_timeout"] = 20

    engine = create_engine(url, **options)

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.close()

    import db_quiet   # counts queries (people vs background) and lets idle background loops skip the database

    @event.listens_for(engine, "before_cursor_execute")
    def _count_query(*_args, **_kwargs):
        db_quiet.on_query()

    import models  # noqa: F401  registers the tables on Base.metadata

    Base.metadata.create_all(engine)
    add_missing_columns(engine)
    SessionLocal.configure(bind=engine)
    _engine = engine
    return engine


def add_missing_columns(engine):
    """
    The one kind of migration Bluff does by itself: add a column that a model
    has but an existing table lacks. Only new columns that are nullable or have
    a server default are added, so existing rows stay valid and nothing is
    ever dropped, renamed or rewritten. Works the same on SQLite and Postgres.
    """

    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())
    added = []
    with engine.begin() as connection:
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                continue
            have = {c["name"] for c in inspector.get_columns(table.name)}
            for column in table.columns:
                if column.name in have:
                    continue
                if not column.nullable and column.server_default is None:
                    raise RuntimeError(f"Can't add required column {table.name}.{column.name} without a default.")
                kind = column.type.compile(dialect=engine.dialect)
                default = ""
                if column.server_default is not None:
                    arg = column.server_default.arg
                    if isinstance(arg, str):
                        value = arg
                    elif hasattr(arg, "text"):
                        value = arg.text
                    else:
                        value = str(arg.compile(dialect=engine.dialect))
                    default = f" DEFAULT {value}"
                connection.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {column.name} {kind}{default}'))
                added.append(f"{table.name}.{column.name}")
    if added:
        print(f"Bluff: added database columns {', '.join(added)}")
    return added


def get_engine():
    return _engine


def get_db():
    """FastAPI dependency: one database session per request."""

    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()