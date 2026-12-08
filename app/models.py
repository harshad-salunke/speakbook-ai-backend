"""The SpeakBook tables (PRD "Data model and API"): the eight original ones, sheets,
sheet_rows, config_changes and tasks for the configurable platform, and voice_sessions.

Supabase Postgres is the database in dev and prod; SQLite is used only by the pytest harness
(APP_ENV=test). Ids are UUID strings and list columns are JSON (jsonb on Postgres).
backend/supabase/schema.sql is the same schema with Row Level Security for direct Supabase
access. New tables and new columns are added at startup (db.create_all + db.sync_columns).
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

Json = JSON().with_variant(JSONB(), "postgresql")


def _id() -> str:
    return str(uuid.uuid4())


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Business(Base):
    __tablename__ = "businesses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    persona: Mapped[str] = mapped_column(String(40), default="custom")
    languages: Mapped[list] = mapped_column(Json, default=list)  # primary first
    owner_name: Mapped[str] = mapped_column(String(120), default="")
    city: Mapped[str] = mapped_column(String(120), default="")
    district: Mapped[str] = mapped_column(String(120), default="")
    state: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(20), default="")
    upi_id: Mapped[str] = mapped_column(String(120), default="")
    profile_json: Mapped[dict] = mapped_column(Json, default=dict)
    briefing_time: Mapped[str] = mapped_column(String(5), default="08:00")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Register(Base):
    __tablename__ = "registers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(60))
    # ledger | money | quantity | attendance | measure | order | collection
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(120))
    fields_json: Mapped[dict] = mapped_column(Json, default=dict)  # full register spec
    settings_json: Mapped[dict] = mapped_column(Json, default=dict)  # rate, wage, prices…
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Person(Base):
    __tablename__ = "people"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    aliases: Mapped[list] = mapped_column(Json, default=list)
    phone: Mapped[str] = mapped_column(String(20), default="")
    whatsapp: Mapped[str] = mapped_column(String(20), default="")
    preferred_language: Mapped[str] = mapped_column(String(10), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Entry(Base):
    __tablename__ = "entries"
    __table_args__ = (Index("ix_entries_biz_reg_time", "business_id", "register_id", "occurred_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    register_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("registers.id", ondelete="CASCADE"), index=True
    )
    person_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("people.id", ondelete="SET NULL"), nullable=True, index=True
    )
    values_json: Mapped[dict] = mapped_column(Json, default=dict)
    amount: Mapped[float] = mapped_column(Float, default=0.0)  # money value of the entry
    delta: Mapped[float] = mapped_column(Float, default=0.0)  # signed effect on person balance
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    source: Mapped[str] = mapped_column(String(20), default="voice")  # voice|bubble|import|skill|app
    confidence: Mapped[float] = mapped_column(Float, default=1.0)
    created_by: Mapped[str] = mapped_column(String(64), default="")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Skill(Base):
    __tablename__ = "skills"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), nullable=True, index=True
    )
    key: Mapped[str] = mapped_column(String(60), default="")
    name: Mapped[str] = mapped_column(String(80))
    icon: Mapped[str] = mapped_column(String(40), default="bolt")
    triggers: Mapped[list] = mapped_column(Json, default=list)
    recipe_json: Mapped[dict] = mapped_column(Json, default=dict)
    pinned_slot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    turn_json: Mapped[dict] = mapped_column(Json, default=dict)
    context_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(20))  # bill|statement|labour_bill|slip|export
    person_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    period: Mapped[str] = mapped_column(String(40), default="")
    storage_path: Mapped[str] = mapped_column(String(300), default="")
    total: Mapped[float] = mapped_column(Float, default=0.0)
    data_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Sheet(Base):
    """A configurable, Excel-like data sheet (PRD "Dynamic business data sheets").

    source: register (a view over a voice register's entries) | people | table (sheet_rows)."""
    __tablename__ = "sheets"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(60))
    title: Mapped[dict] = mapped_column(Json, default=dict)  # {"en":..,"hi":..}
    icon: Mapped[str] = mapped_column(String(40), default="table_chart")
    module: Mapped[str] = mapped_column(String(40), default="custom")
    source: Mapped[str] = mapped_column(String(20), default="table")
    register_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    columns_json: Mapped[list] = mapped_column(Json, default=list)
    origin: Mapped[str] = mapped_column(String(20), default="template")  # template|register|ai|owner
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SheetRow(Base):
    __tablename__ = "sheet_rows"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    sheet_id: Mapped[str] = mapped_column(String(36), ForeignKey("sheets.id", ondelete="CASCADE"), index=True)
    values_json: Mapped[dict] = mapped_column(Json, default=dict)
    source: Mapped[str] = mapped_column(String(20), default="app")  # app|voice|document|invoice|image|agent
    created_by: Mapped[str] = mapped_column(String(64), default="")
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ConfigChange(Base):
    """A proposed change to the business configuration. Nothing is applied until the owner
    approves it and it passes validation again at apply time."""
    __tablename__ = "config_changes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    agent: Mapped[str] = mapped_column(String(40), default="configuration")
    kind: Mapped[str] = mapped_column(String(30))  # see agents/configuration.py CHANGE_KINDS
    payload_json: Mapped[dict] = mapped_column(Json, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending|applied|rejected
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Task(Base):
    """An action from an approved recommendation (Action & Automation Agent)."""
    __tablename__ = "tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    detail: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(String(40), default="manual")  # see agents/actions.py POLICY
    payload_json: Mapped[dict] = mapped_column(Json, default=dict)
    insight_key: Mapped[str] = mapped_column(String(120), default="")
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed|approved|done|dismissed
    result_json: Mapped[dict] = mapped_column(Json, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Import(Base):
    __tablename__ = "imports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_id)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    image_path: Mapped[str] = mapped_column(String(300), default="")
    rows_json: Mapped[list] = mapped_column(Json, default=list)
    status: Mapped[str] = mapped_column(String(20), default="review")  # review|imported|discarded
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class VoiceSession(Base):
    """A voice session's short-lived state (pending confirmation or follow-up, last answers),
    so any worker or replica can continue a conversation (gap G1). Expires after
    SESSION_TTL_SECONDS; never holds screen text beyond the turn that used it."""
    __tablename__ = "voice_sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    business_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("businesses.id", ondelete="CASCADE"), index=True
    )
    data_json: Mapped[dict] = mapped_column(Json, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
