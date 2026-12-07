import os

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

from .models import Base

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./erp.db")

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db():
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns():
    """Bei Updates neue Spalten in bestehende Tabellen einfügen (Daten bleiben erhalten)."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in existing:
                    continue
                coltype = col.type.compile(dialect=engine.dialect)
                default = ""
                if col.default is not None and getattr(col.default, "is_scalar", False):
                    val = col.default.arg
                    if isinstance(val, bool):
                        val = "TRUE" if val else "FALSE"
                    elif isinstance(val, str):
                        val = "'" + val.replace("'", "''") + "'"
                    default = f" DEFAULT {val}"
                q = engine.dialect.identifier_preparer.quote
                conn.execute(text(f'ALTER TABLE {q(table.name)} ADD COLUMN {q(col.name)} {coltype}{default}'))
