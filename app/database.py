"""
database.py — SQLite storage layer via SQLAlchemy (async-compatible via sync pool).
Schema:
  events          — all ingested StoreEvent rows
  pos_transactions — loaded from CSV at startup
"""

import os
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import (
    create_engine, Column, String, Boolean, Float, Integer,
    DateTime, Text, UniqueConstraint, Index, event as sa_event,
    StaticPool,
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session

logger = logging.getLogger(__name__)

DB_PATH = os.getenv("DB_PATH", "data/store_intelligence.db")

# Support :memory: for tests — use StaticPool + single connection
if DB_PATH == ":memory:":
    DATABASE_URL = "sqlite://"
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
else:
    DATABASE_URL = f"sqlite:///{DB_PATH}"
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        echo=False,
    )

    @sa_event.listens_for(engine, "connect")
    def set_wal(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA journal_mode=WAL")
        dbapi_conn.execute("PRAGMA synchronous=NORMAL")

SessionLocal = sessionmaker(bind=engine, autocommit=False, autoflush=False)
Base = declarative_base()


# ── ORM Models ────────────────────────────────────────────────────────────────

class DBEvent(Base):
    __tablename__ = "events"

    event_id    = Column(String, primary_key=True)
    store_id    = Column(String,  nullable=False, index=True)
    camera_id   = Column(String,  nullable=False)
    visitor_id  = Column(String,  nullable=False, index=True)
    event_type  = Column(String,  nullable=False, index=True)
    timestamp   = Column(DateTime, nullable=False, index=True)
    zone_id     = Column(String,  nullable=True)
    dwell_ms    = Column(Integer, default=0)
    is_staff    = Column(Boolean, default=False)
    confidence  = Column(Float,   default=1.0)
    queue_depth = Column(Integer, nullable=True)
    sku_zone    = Column(String,  nullable=True)
    session_seq = Column(Integer, default=0)
    ingested_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("ix_events_store_ts", "store_id", "timestamp"),
        Index("ix_events_visitor",  "store_id", "visitor_id"),
    )


class DBTransaction(Base):
    __tablename__ = "pos_transactions"

    order_id     = Column(String, primary_key=True)
    store_id     = Column(String,  nullable=False, index=True)
    order_date   = Column(String,  nullable=False)
    order_time   = Column(String,  nullable=False)
    timestamp    = Column(DateTime, nullable=False, index=True)
    product_id   = Column(String,  nullable=True)
    brand_name   = Column(String,  nullable=True)
    total_amount = Column(Float,   default=0.0)


# ── Init ──────────────────────────────────────────────────────────────────────

def init_db():
    """Create tables and load POS data from CSV."""
    import os
    os.makedirs(os.path.dirname(DB_PATH) if os.path.dirname(DB_PATH) else ".", exist_ok=True)
    Base.metadata.create_all(bind=engine, checkfirst=True)
    _load_pos_transactions()
    logger.info(f"Database ready: {DB_PATH}")


def _load_pos_transactions():
    """Load pos_transactions.csv into DB (idempotent)."""
    import csv
    csv_path = os.getenv("POS_CSV", "data/pos_transactions.csv")
    if not os.path.exists(csv_path):
        logger.warning(f"POS CSV not found: {csv_path}")
        return

    with get_db() as db:
        existing = db.query(DBTransaction).count()
        if existing > 0:
            logger.info(f"POS transactions already loaded ({existing} rows)")
            return

        rows = []
        with open(csv_path) as f:
            for row in csv.DictReader(f):
                try:
                    dt_str = f"{row['order_date']} {row['order_time']}"
                    # Handle DD-MM-YYYY format
                    for fmt in ("%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
                        try:
                            dt = datetime.strptime(dt_str, fmt).replace(tzinfo=timezone.utc)
                            break
                        except ValueError:
                            continue
                    else:
                        logger.warning(f"Cannot parse date: {dt_str}")
                        continue

                    rows.append(DBTransaction(
                        order_id=str(row["order_id"]),
                        store_id=row["store_id"],
                        order_date=row["order_date"],
                        order_time=row["order_time"],
                        timestamp=dt,
                        product_id=row.get("product_id"),
                        brand_name=row.get("brand_name"),
                        total_amount=float(row.get("total_amount", 0) or 0),
                    ))
                except Exception as e:
                    logger.warning(f"POS row error: {e} — {row}")

        db.bulk_save_objects(rows)
        db.commit()
        logger.info(f"Loaded {len(rows)} POS transactions from {csv_path}")


# ── Session helper ────────────────────────────────────────────────────────────

@contextmanager
def get_db():
    """Yield a SQLAlchemy session; commit on success, rollback on error."""
    db: Session = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
