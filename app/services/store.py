"""Database reads/writes shared by the orchestrator, routes and skills.

People are matched across scripts: speech in hi-IN gives "रमेश", in en-IN "Ramesh"; both must
land on the same person. Matching uses a consonant skeleton of a rough romanization plus
difflib similarity.
"""

import difflib
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import now_ist
from app.models import Business, Entry, Person, Register
from app.services.calc import IST

# ── Rough Indic → Latin romanization (for matching only, never shown) ──────────────────────
_DEV_CONS = {
    "क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
    "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
    "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
    "श": "sh", "ष": "sh", "स": "s", "ह": "h", "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "d", "ढ़": "dh",
    "फ़": "f",
}
_DEV_VOW = {
    "अ": "a", "आ": "aa", "इ": "i", "ई": "ee", "उ": "u", "ऊ": "oo", "ए": "e", "ऐ": "ai", "ओ": "o", "औ": "au",
    "ऋ": "ri", "ा": "aa", "ि": "i", "ी": "ee", "ु": "u", "ू": "oo", "े": "e", "ै": "ai", "ो": "o", "ौ": "au",
    "ृ": "ri", "ं": "n", "ँ": "n", "ः": "h", "्": "",
}


def romanize(text: str) -> str:
    out = []
    for ch in text:
        if ch in _DEV_CONS:
            out.append(_DEV_CONS[ch])
        elif ch in _DEV_VOW:
            out.append(_DEV_VOW[ch])
        elif ch.isascii():
            out.append(ch.lower())
    return "".join(out)


def skeleton(name: str) -> str:
    r = romanize(name.lower())
    r = r.replace("w", "v").replace("ph", "f").replace("sh", "s").replace("kh", "k").replace("chh", "ch")
    r = re.sub(r"(.)h", r"\1", r)  # aspiration varies across spellings
    r = re.sub(r"[aeiou]+", "", r)
    return re.sub(r"(.)\1+", r"\1", r)


def name_score(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a.strip().lower() == b.strip().lower():
        return 1.0
    sa, sb = skeleton(a), skeleton(b)
    if sa and sa == sb:
        return 0.95
    ra, rb = romanize(a.lower()), romanize(b.lower())
    ratio = difflib.SequenceMatcher(None, ra, rb).ratio()
    if sa and sb:
        ratio = max(ratio, difflib.SequenceMatcher(None, sa, sb).ratio() * 0.9)
    return ratio


def now() -> datetime:
    """Now, in IST (the only clock the app uses)."""
    return now_ist()


def new_batch() -> str:
    return uuid.uuid4().hex[:12]


def is_archived(reg: Register) -> bool:
    return bool((reg.settings_json or {}).get("archived_at"))


async def registers(db: AsyncSession, biz: Business, include_archived: bool = False) -> list[Register]:
    """The business's registers in order. Archived (removed by voice) registers are hidden
    unless asked for: their entries are kept so re-adding the register restores them."""
    rows = await db.execute(select(Register).where(Register.business_id == biz.id).order_by(Register.position))
    return [r for r in rows.scalars() if include_archived or not is_archived(r)]


async def people(db: AsyncSession, biz: Business) -> list[Person]:
    rows = await db.execute(select(Person).where(Person.business_id == biz.id).order_by(Person.name))
    return list(rows.scalars())


def match_people(name: str, candidates: list[Person], threshold: float = 0.82) -> list[Person]:
    """All people whose name (or alias, or first name) matches `name`, best first."""
    scored = []
    queries = [(name, 1.0)]
    if len(name.split()) > 1:  # chat title "Ramesh Patil" vs saved "Ramesh"
        queries.append((name.split()[0], 0.97))
    for p in candidates:
        names = [p.name, *(p.aliases or [])]
        first = p.name.split()[0] if p.name.split() else p.name
        names.append(first)
        s = max(name_score(q, n) * w for q, w in queries for n in names)
        if s >= threshold:
            scored.append((s, p))
    scored.sort(key=lambda x: -x[0])
    if scored and scored[0][0] >= 0.99:
        exact = [p for s, p in scored if s >= 0.99]
        return exact
    return [p for _, p in scored]


MAX_ALIASES = 10


def learn_alias(person: Person, spoken: str, trusted: bool = False) -> bool:
    """Self-learning: remember how this owner says / writes a person's name, so next time it is
    an exact match instead of a guess. Learned only when unambiguous: the whole spoken name is
    already a close match (≥ 0.9, e.g. "Sureshbhai", "सुरेश"), or `trusted` (the open WhatsApp
    chat IS this person: "Suresh Patil"). Never from a first-name-only match."""
    s = " ".join(spoken.split()).strip()
    if len(s) < 3 or len(s) > 60 or any(ch.isdigit() for ch in s):
        return False
    known = [person.name, *(person.aliases or [])]
    if any(k.strip().lower() == s.lower() for k in known) or len(person.aliases or []) >= MAX_ALIASES:
        return False
    if not trusted and max(name_score(s, k) for k in known) < 0.9:
        return False
    person.aliases = [*(person.aliases or []), s]  # reassigned so the JSON change is saved
    return True


async def get_or_create_person(db: AsyncSession, biz: Business, name: str, all_people: list[Person],
                               trusted_alias: bool = False) -> Person:
    found = match_people(name, all_people)
    if found:
        if len(found) == 1:
            learn_alias(found[0], name, trusted=trusted_alias)
        return found[0]
    p = Person(business_id=biz.id, name=name.strip().title() if name.isascii() else name.strip())
    db.add(p)
    await db.flush()
    all_people.append(p)
    return p


async def entries(
    db: AsyncSession,
    biz_id: str,
    register_ids: list[str] | None = None,
    person_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int | None = None,
) -> list[Entry]:
    # Everything is IST (app/core/clock.py): bounds are compared in IST, the zone timestamps are
    # saved in (SQLite, the test database, compares the stored wall-clock text).
    if start is not None and start.tzinfo is not None:
        start = start.astimezone(IST)
    if end is not None and end.tzinfo is not None:
        end = end.astimezone(IST)
    q = select(Entry).where(Entry.business_id == biz_id, Entry.deleted_at.is_(None))
    if register_ids:
        q = q.where(Entry.register_id.in_(register_ids))
    if person_id:
        q = q.where(Entry.person_id == person_id)
    if start:
        q = q.where(Entry.occurred_at >= start)
    if end:
        q = q.where(Entry.occurred_at < end)
    q = q.order_by(Entry.occurred_at.desc())
    if limit:
        q = q.limit(limit)
    return list((await db.execute(q)).scalars())


def as_dict(e: Entry) -> dict:
    occurred = e.occurred_at
    if occurred.tzinfo is None:  # SQLite returns naive datetimes
        occurred = occurred.replace(tzinfo=IST)
    return {"id": e.id, "amount": e.amount or 0.0, "delta": e.delta or 0.0, "values": e.values_json or {},
            "occurred_at": occurred, "person_id": e.person_id, "register_id": e.register_id}


def entry_json(e: Entry, reg: Register | None = None, person: Person | None = None) -> dict:
    d = as_dict(e)
    return {
        "id": e.id, "register_id": e.register_id, "register_key": reg.key if reg else None,
        "register_title": reg.title if reg else None, "kind": reg.kind if reg else None,
        "person_id": e.person_id, "person_name": person.name if person else None,
        "values": e.values_json or {}, "amount": e.amount, "delta": e.delta,
        "occurred_at": d["occurred_at"].astimezone(IST).isoformat(), "source": e.source,
        "confidence": e.confidence,
    }


async def undo_last_batch(db: AsyncSession, biz: Business) -> list[Entry]:
    """Soft-delete the most recent entry batch (one spoken sentence), any time within the day."""
    latest = await entries(db, biz.id, limit=1)
    if not latest:
        return []
    batch = (latest[0].values_json or {}).get("batch")
    victims = [latest[0]]
    if batch:
        recent = await entries(db, biz.id, limit=20)
        victims = [e for e in recent if (e.values_json or {}).get("batch") == batch]
    now = now_ist()
    for e in victims:
        e.deleted_at = now
    await db.commit()
    return victims
