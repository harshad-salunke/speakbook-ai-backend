"""The one clock: India Standard Time (UTC+05:30) everywhere.

Every "now", every saved timestamp (models' defaults, deleted_at, updated_at...) and every
day / week / month boundary is IST. Postgres stores timestamptz (an instant) either way; the
pytest SQLite database stores wall-clock text, so using one zone everywhere keeps its date
comparisons right too. A timestamp read back without a zone is IST.
"""

from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def now_ist() -> datetime:
    return datetime.now(IST)


def ist(d: datetime | None) -> datetime | None:
    """Any datetime as IST (a naive one is taken to be IST already)."""
    if d is None:
        return None
    return d.replace(tzinfo=IST) if d.tzinfo is None else d.astimezone(IST)
