"""Shared state for one voice turn: the business, its registers and people, the owner's
languages, the screen context and the session (pending confirmation / follow-up)."""

import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import Business, Person, Register
from app.services import store
from app.services.lang import pack
from app.services.messages import base_lang
from app.services.personas import title_in
from app.services.rules import RegSpec

settings = get_settings()

MESSAGING_APPS = {"com.whatsapp", "com.whatsapp.w4b", "com.google.android.apps.messaging", "org.telegram.messenger",
                  "com.samsung.android.messaging", "com.facebook.orca", "com.instagram.android",
                  "com.truecaller", "com.android.mms", "com.jio.join"}
EMAIL_APPS = {"com.google.android.gm", "com.microsoft.office.outlook", "com.yahoo.mobile.client.android.mail"}


@dataclass
class ScreenContext:
    app: str = ""
    app_type: str = ""  # messaging | email | browser | other | self
    box_focused: bool = False
    box_text: str = ""
    chat_title: str = ""
    selected_text: str = ""
    clipboard: str = ""
    last_message: str = ""
    password: bool = False
    surface: str = "app"  # app | bubble
    register_key: str = ""  # mic scoped to a register screen

    @classmethod
    def parse(cls, d: dict | None) -> "ScreenContext":
        d = d or {}
        c = cls(**{k: d.get(k) for k in cls.__dataclass_fields__ if d.get(k) is not None})
        if not c.app_type:
            c.app_type = ("messaging" if c.app in MESSAGING_APPS else "email" if c.app in EMAIL_APPS
                          else "self" if c.surface == "app" else "other")
        return c

    @property
    def can_type(self) -> bool:
        """Any app's text box (WhatsApp, Gmail, SMS, a form…), never a password field."""
        return self.surface == "bubble" and self.box_focused and not self.password

    @property
    def incoming(self) -> str:
        return self.selected_text or self.clipboard or self.last_message or ""


# ── Sessions (in memory; one process per deployment is fine for v1) ───────────────────────
_SESSIONS: dict[str, dict] = {}


def get_session(session_id: str) -> tuple[str, dict]:
    now = time.time()
    for k in [k for k, v in _SESSIONS.items() if now - v["updated"] > settings.session_ttl_seconds]:
        _SESSIONS.pop(k, None)
    if not session_id or session_id not in _SESSIONS:
        session_id = session_id or uuid.uuid4().hex
        _SESSIONS[session_id] = {"pending": None, "history": [], "updated": now}
    s = _SESSIONS[session_id]
    s["updated"] = now
    return session_id, s


@dataclass
class Out:
    intent: str
    output_mode: str = "speak"
    type_text: str | None = None
    speak_text: str | None = None
    card: dict | None = None
    followup: dict | None = None
    actions: list[dict] = field(default_factory=list)
    entries: list[dict] = field(default_factory=list)
    document: dict | None = None
    chime: bool = False
    reopen_mic: int = 0
    ok: bool = True
    replace_box: bool = False  # the answer was made FROM the box text -> replace it, don't append
    speak_lang: str | None = None  # language of speak_text when it differs from the owner's

    def to_json(self, session_id: str, lang: str) -> dict:
        return {"intent": self.intent, "output_mode": self.output_mode, "type_text": self.type_text,
                "speak_text": self.speak_text, "card": self.card, "followup": self.followup,
                "actions": self.actions, "entries": self.entries, "document": self.document,
                "chime": self.chime, "reopen_mic": self.reopen_mic, "ok": self.ok,
                "replace_box": self.replace_box,
                "session_id": session_id, "lang": self.speak_lang or lang}


@dataclass
class C:
    db: AsyncSession
    biz: Business
    user_id: str
    regs: list[RegSpec]
    reg_models: dict[str, Register]
    people: list[Person]
    ctx: ScreenContext
    session: dict
    source: str = "voice"
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def langs(self) -> list[str]:
        return list(self.biz.languages or ["hi"])

    @property
    def lang(self) -> str:
        return self.langs[0]

    @property
    def rtl(self) -> bool:
        return pack(self.lang).rtl

    def reg(self, key: str) -> RegSpec | None:
        return next((r for r in self.regs if r.key == key), None)

    def reg_by_id(self, rid: str) -> RegSpec | None:
        return next((r for r in self.regs if r.id == rid), None)

    def kinds(self, *kinds: str) -> list[RegSpec]:
        return [r for r in self.regs if r.kind in kinds]

    def title(self, reg: RegSpec) -> str:
        return title_in(reg.spec.get("title") or reg.key, self.lang)

    def person_by_id(self, pid: str | None) -> Person | None:
        return next((p for p in self.people if p.id == pid), None) if pid else None

    def recipient_lang(self, person: Person | None) -> str:
        """Typed replies: the person's preferred language, else the owner's primary language
        romanized for Hindi/Marathi (how WhatsApp messages are usually written)."""
        if person and person.preferred_language:
            return person.preferred_language
        if self.lang in ("hi", "mr"):
            return f"{self.lang}_latn"
        return self.lang if base_lang(self.lang) == self.lang else "en"


async def load(db: AsyncSession, biz: Business, user_id: str, ctx: dict | None, session: dict,
               source: str = "voice") -> C:
    reg_rows = await store.registers(db, biz)
    regs = [RegSpec(id=r.id, key=r.key, kind=r.kind, spec=r.fields_json or {}, settings=r.settings_json or {})
            for r in reg_rows]
    return C(db=db, biz=biz, user_id=user_id, regs=regs, reg_models={r.id: r for r in reg_rows},
             people=await store.people(db, biz), ctx=ScreenContext.parse(ctx), session=session, source=source)
