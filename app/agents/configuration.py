"""Business Configuration Agent: understands the business and configures modules, sheets,
columns and workflows.

Nothing it suggests is applied on its own. Suggestions are saved as pending ConfigChange rows,
validated when proposed (dry run) and validated again when the owner approves them.
"""

import hashlib
import json
import logging
import re
from datetime import datetime, timezone

from sqlalchemy import select

from app.core.clock import now_ist
from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.registry import register
from app.models import ConfigChange, Conversation, Entry
from app.services import catalog, gemini
from app.services import sheets as sheet_svc
from app.services.personas import t, title_in

log = logging.getLogger("speakbook")

_ADD_COLUMN = re.compile(
    r"(?:add|jodo|jod do|daalo|जोड़ो|जोडा)\s+(?:a\s+)?(?:column|field|कॉलम)\s+['\"]?(?P<col>[\w\s]+?)['\"]?\s+"
    r"(?:to|in|mein|में|मध्ये)\s+(?:the\s+)?['\"]?(?P<sheet>[\w\s]+?)['\"]?(?:\s+sheet)?\s*$", re.IGNORECASE)
_NEW_SHEET = re.compile(
    r"(?:new|naya|nayi|nai|नया|नई|नयी|नवीन|नवी|create|make|banao)\s+(?:sheet|register|notebook|शीट|रजिस्टर|नोटबुक|वही)"
    r"\s*(?:banao|बनाओ|for|:)?\s*['\"]?"
    r"(?P<name>[^,:'\"]+?)['\"]?(?:\s+(?:with(?:\s+columns?)?|columns?|jisme|जिसमें|जिसमे|ज्यात|ज्यामध्ये)\s*:?\s*(?P<cols>.+))?$",
    re.IGNORECASE)
# "ek naya sheet banao delivery boy ke naam aur area": the sheet is "delivery boy", the columns follow "ke".
_NEW_SHEET_OF = re.compile(
    r"(?:new|naya|nayi|nai|नया|नई|नयी|नवीन|नवी)\s+(?:sheet|register|notebook|शीट|रजिस्टर|नोटबुक|वही)"
    r"\s*(?:banao|bana do|banaiye|बनाओ|बनाइए|बनवा|बनवा)?\s*[:,]?\s*"
    r"(?P<name>.+?)\s+(?:ke|ki|ka|के|की|का|चे|ची|चा|साठी)\s+(?P<cols>.+)$",
    re.IGNORECASE)
# Hints said back to the owner, in their language (finale audit BUG-10: these were English only).
_HINT = {
    "say_like": t("Say it like: 'new sheet Repairs with columns customer, item, date, charge'",
                  "ऐसे बोलिए: 'नया शीट रिपेयर, जिसमें ग्राहक, सामान, तारीख, चार्ज'",
                  "असे बोला: 'नवीन शीट दुरुस्ती, ज्यात ग्राहक, वस्तू, तारीख, चार्ज'"),
    "busy": t("AI is busy; try again or say the columns", "AI अभी व्यस्त है; फिर से बोलिए या कॉलम बताइए",
              "AI सध्या व्यस्त आहे; पुन्हा बोला किंवा कॉलम सांगा"),
    "nothing": t("AI returned nothing usable", "समझ नहीं आया; शीट का नाम और कॉलम बताइए",
                 "समजले नाही; शीटचे नाव आणि कॉलम सांगा"),
    "what": t("Say what you want to track", "बताइए क्या लिखकर रखना है", "काय नोंदवायचे ते सांगा"),
}


_REMOVE_WORDS = r"(?:remove|delete|drop|hatao|hata\s+do|nikalo|हटाओ|हटा\s+दो|काढा)"
_COL_WORDS = r"(?:column|field|कॉलम)"
_SHEET_NAME = r"(?:the\s+)?['\"]?(?P<sheet>[\w\s]+?)['\"]?(?:\s+sheet)?"
_REMOVE_COLUMN = re.compile(
    rf"{_REMOVE_WORDS}\s+(?:the\s+)?{_COL_WORDS}\s+['\"]?(?P<col>[\w\s]+?)['\"]?\s+(?:from|se|से|मधून)\s+"
    rf"{_SHEET_NAME}\s*$", re.IGNORECASE)
_DELETE_SHEET = re.compile(
    rf"(?:{_REMOVE_WORDS}\s+(?:the\s+)?(?:sheet|शीट)\s+['\"]?(?P<a>[\w\s]+?)['\"]?"
    rf"|['\"]?(?P<b>[\w\s]+?)['\"]?\s+(?:sheet|शीट)\s+{_REMOVE_WORDS})\s*$", re.IGNORECASE)
_RENAME_COLUMN = re.compile(
    rf"rename\s+(?:the\s+)?{_COL_WORDS}\s+['\"]?(?P<col>[\w\s]+?)['\"]?\s+(?:in|of)\s+{_SHEET_NAME}\s+to\s+"
    r"['\"]?(?P<new>[\w\s]+?)['\"]?\s*$", re.IGNORECASE)
_RETYPE_COLUMN = re.compile(
    rf"(?:change|make|set)\s+(?:the\s+)?{_COL_WORDS}\s+['\"]?(?P<col>[\w\s]+?)['\"]?\s+(?:in|of)\s+{_SHEET_NAME}\s+"
    r"(?:to|into)\s+(?:a\s+)?(?P<type>text|number|money|date|phone|bool)(?:\s+column)?\s*$", re.IGNORECASE)
CHANGE_KINDS = ("enable_module", "add_sheet", "add_column", "remove_column", "update_column", "delete_sheet")


def slug(s: str, prefix: str = "c") -> str:
    """A key from a name. Names in Devanagari / any non-Latin script have no a-z letters: they get a stable
    key from the name itself (so 'ग्राहक' and 'तारीख' never both become 'field')."""
    key = re.sub(r"[^a-z0-9]+", "_", s.strip().lower()).strip("_")[:40]
    if key and key[0].isalpha():
        return key
    if not s.strip():
        return "field"
    return f"{prefix}_{hashlib.sha1(s.strip().lower().encode()).hexdigest()[:8]}"


def guess_type(name: str) -> str:
    low = name.lower()
    if any(w in low for w in ("date", "tarikh", "तारीख", "expiry", "due")):
        return "date"
    if any(w in low for w in ("phone", "mobile", "फ़ोन", "फोन")):
        return "phone"
    if any(w in low for w in ("price", "amount", "rate", "cost", "fee", "salary", "charge", "paisa", "kharcha", "dam", "daam", "रकम", "दाम", "रेट")):
        return "money"
    if any(w in low for w in ("qty", "quantity", "count", "number", "age", "मात्रा", "संख्या")):
        return "number"
    return "text"


@register
class ConfigurationAgent(Agent):
    name = "configuration"
    title = "Business Configuration Agent"
    description = "Sets up modules, sheets, columns and workflows for the business type; proposes changes for approval."
    intents = ("config.recommend", "config.propose", "config.apply", "config.reject", "config.overview")
    keywords = ("sheet", "column", "field", "module", "शीट", "कॉलम", "naya register", "नया रजिस्टर", "setup", "configure")
    priority = 2

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        intent = req.intent or ("config.propose" if req.text else "config.recommend")
        if intent == "config.overview":
            return AgentResult(self.name, intent, data=await self.overview(ctx))
        if intent == "config.recommend":
            props = await self.recommend(ctx)
            return AgentResult(self.name, intent, proposals=props, needs_approval=bool(props),
                               speak_text=_tx(ctx.lang, len(props)))
        if intent == "config.propose":
            try:
                if req.payload.get("kind"):
                    props = await self.propose_structured(ctx, req.payload)
                else:
                    props = await self.propose(ctx, req.text)
            except sheet_svc.SheetError as e:
                return AgentResult(self.name, intent, ok=False, error=str(e), speak_text=str(e))
            return AgentResult(self.name, intent, proposals=props, needs_approval=bool(props),
                               speak_text=_tx(ctx.lang, len(props)))
        if intent in ("config.apply", "config.reject"):
            cid = str(req.payload.get("change_id") or "")
            try:
                ch = await self.decide(ctx, cid, approve=intent == "config.apply")
            except sheet_svc.SheetError as e:
                return AgentResult(self.name, intent, ok=False, error=str(e))
            return AgentResult(self.name, intent, data={"change": change_json(ch, ctx.lang)})
        return AgentResult(self.name, intent, ok=False, error="Unknown intent")

    async def overview(self, ctx: AgentContext) -> dict:
        await ctx.sheets()
        active = set(ctx.modules)
        bt = catalog.business_type(ctx.biz.persona)
        return {"persona": ctx.biz.persona, "modules": [
            {"key": k, "title": title_in(m["title"], ctx.lang), "layer": m["layer"], "active": k in active,
             "recommended": k in bt["essential"] or k in bt["optional"]}
            for k, m in catalog.MODULES.items()]}

    # ── recommendations from business type + data signals ─────────────────────────────────
    async def recommend(self, ctx: AgentContext) -> list[dict]:
        await ctx.sheets()
        active = set(ctx.modules)
        bt = catalog.business_type(ctx.biz.persona)
        text = await self._signal_text(ctx)
        out = []
        for m in bt["optional"]:
            if m in active:
                continue
            hits = [w for w in catalog.MODULE_SIGNALS.get(m, []) if w in text]
            if not hits:
                continue
            reason = title_in(t("You mentioned {w}; the {m} module adds {s}.",
                                "आपने {w} का ज़िक्र किया; {m} मॉड्यूल से {s} जुड़ेंगे।",
                                "तुम्ही {w} चा उल्लेख केला; {m} मॉड्यूलने {s} जोडले जातील."), ctx.lang).format(
                w=", ".join(hits[:2]), m=title_in(catalog.MODULES[m]["title"], ctx.lang),
                s=", ".join(title_in(catalog.SHEET_TEMPLATES[s]["title"], ctx.lang)
                            for s in catalog.MODULES[m].get("sheets", [])) or "-")
            ch = await self._save(ctx, "enable_module", {"module": m}, reason)
            if ch:
                out.append(change_json(ch, ctx.lang))
        out.extend(change_json(c, ctx.lang) for c in await pending(ctx) if c.id not in {o["id"] for o in out})
        return out

    async def _signal_text(self, ctx: AgentContext) -> str:
        """Recent words the owner used: conversation transcripts and entry notes/items."""
        parts = [ctx.biz.name or ""]
        conv = await ctx.db.execute(select(Conversation.turn_json).where(Conversation.business_id == ctx.biz.id)
                                    .order_by(Conversation.created_at.desc()).limit(50))
        for (tj,) in conv:
            parts.append(str((tj or {}).get("said") or ""))
        ent = await ctx.db.execute(select(Entry.values_json).where(Entry.business_id == ctx.biz.id,
                                                                    Entry.deleted_at.is_(None))
                                   .order_by(Entry.occurred_at.desc()).limit(200))
        for (vj,) in ent:
            v = vj or {}
            parts.extend(str(v.get(k) or "") for k in ("note", "item"))
        return " ".join(parts).lower()

    # ── proposals from the owner's words ──────────────────────────────────────────────────
    async def propose(self, ctx: AgentContext, text: str) -> list[dict]:
        existing = await ctx.sheets()
        keys = {s.key for s in existing}
        text = (text or "").strip()
        if not text:
            raise sheet_svc.SheetError(title_in(_HINT["what"], ctx.lang))
        edit = await self._propose_edit(ctx, text, existing)
        if edit is not None:
            return edit
        m = _ADD_COLUMN.search(text)
        if m:
            sheet = _find_sheet(existing, m.group("sheet"), ctx.lang)
            if sheet is None:
                raise sheet_svc.SheetError(f"No sheet called '{m.group('sheet').strip()}'")
            col = {"key": slug(m.group("col")), "title": {ctx.lang: m.group("col").strip(), "en": m.group("col").strip()},
                   "type": guess_type(m.group("col"))}
            sheet_svc.validate_column(col, keys)  # dry run
            ch = await self._save(ctx, "add_column", {"sheet": sheet.key, "column": col},
                                  f"Add '{m.group('col').strip()}' to {title_in(sheet.title, ctx.lang)}", force=True)
            return [change_json(ch, ctx.lang)]
        m = _NEW_SHEET.search(text)
        if not (m and m.group("cols")):
            m = _NEW_SHEET_OF.search(text) or m
        if m and m.group("cols"):
            name = m.group("name").strip()
            cols = [c.strip() for c in re.split(r",|\band\b|\baur\b|और|आणि", m.group("cols")) if c.strip()]
            spec = {"key": slug(name, "nb"), "title": {ctx.lang: name, "en": name}, "module": "custom",
                    "columns": [{"key": slug(c), "title": {ctx.lang: c, "en": c}, "type": guess_type(c),
                                 "required": i == 0} for i, c in enumerate(cols)]}
            return [change_json(await self._propose_sheet(ctx, spec, keys, f"New sheet '{name}'"), ctx.lang)]
        # Free-form need ("mujhe har customer ka birthday yaad rakhna hai"): ask Gemini for a spec.
        spec = await self._ai_spec(ctx, text, existing)
        if spec.get("kind") == "add_column":
            sheet = next((s for s in existing if s.key == spec.get("sheet")), None)
            if sheet is None:
                raise sheet_svc.SheetError("Couldn't tell which sheet to change")
            sheet_svc.validate_column(spec.get("column") or {}, keys)
            ch = await self._save(ctx, "add_column", {"sheet": sheet.key, "column": spec["column"]},
                                  spec.get("reason") or text, force=True)
            return [change_json(ch, ctx.lang)]
        return [change_json(await self._propose_sheet(ctx, spec.get("sheet") or spec, keys, spec.get("reason") or text),
                            ctx.lang)]

    async def _propose_edit(self, ctx: AgentContext, text: str, existing) -> list[dict] | None:
        """Remove a column, delete a sheet, rename or retype a column, from the owner's words."""
        m = _REMOVE_COLUMN.search(text)
        if m:
            sheet = _require_sheet(existing, m.group("sheet"), ctx.lang)
            col = _require_column(sheet, m.group("col"), ctx.lang)
            return await self.propose_structured(ctx, {"kind": "remove_column", "sheet": sheet.key, "column": col["key"]})
        m = _RENAME_COLUMN.search(text)
        if m:
            sheet = _require_sheet(existing, m.group("sheet"), ctx.lang)
            col = _require_column(sheet, m.group("col"), ctx.lang)
            new = m.group("new").strip()
            return await self.propose_structured(ctx, {"kind": "update_column", "sheet": sheet.key, "column": col["key"],
                                                       "changes": {"title": {**col["title"], ctx.lang: new, "en": new}}})
        m = _RETYPE_COLUMN.search(text)
        if m:
            sheet = _require_sheet(existing, m.group("sheet"), ctx.lang)
            col = _require_column(sheet, m.group("col"), ctx.lang)
            return await self.propose_structured(ctx, {"kind": "update_column", "sheet": sheet.key, "column": col["key"],
                                                       "changes": {"type": m.group("type").lower()}})
        m = _DELETE_SHEET.search(text)
        if m:
            sheet = _require_sheet(existing, m.group("a") or m.group("b"), ctx.lang)
            return await self.propose_structured(ctx, {"kind": "delete_sheet", "sheet": sheet.key})
        return None

    async def propose_structured(self, ctx: AgentContext, p: dict) -> list[dict]:
        """A change described as data (from the app's sheet editor or the text parser above).
        Dry-run validated now; validated again when the owner approves it."""
        kind = str(p.get("kind") or "")
        sheet_key = str(p.get("sheet") or "")
        if kind == "remove_column":
            col_key = str(p.get("column") or "")
            s = await sheet_svc.check_remove_column(ctx.db, ctx.biz, sheet_key, col_key)
            col = sheet_svc._column(s, col_key)
            reason = title_in(t("Remove '{c}' from {s}. Saved values stay hidden and come back if it is added again.",
                                "{s} से '{c}' हटाएँ। पुरानी वैल्यू छिपी रहेंगी, फिर जोड़ने पर वापस आएँगी।",
                                "{s} मधून '{c}' काढा. जुन्या नोंदी लपतील, पुन्हा जोडल्यास परत येतील."), ctx.lang)
            payload = {"sheet": sheet_key, "column": col_key}
            reason = reason.format(c=title_in(col["title"], ctx.lang), s=title_in(s.title, ctx.lang))
        elif kind == "update_column":
            col_key = str(p.get("column") or "")
            changes = p.get("changes") or {}
            if not isinstance(changes, dict):
                raise sheet_svc.SheetError("Changes must be an object")
            s, new, converted = await sheet_svc.check_update_column(ctx.db, ctx.biz, sheet_key, col_key, changes)
            payload = {"sheet": sheet_key, "column": col_key, "changes": changes}
            reason = title_in(t("Change '{c}' in {s}", "{s} में '{c}' बदलें", "{s} मध्ये '{c}' बदला"), ctx.lang).format(
                c=title_in(new["title"], ctx.lang), s=title_in(s.title, ctx.lang))
            if converted:
                reason += f" ({len(converted)} row(s) converted)"
        elif kind == "delete_sheet":
            s, rows = await sheet_svc.check_delete_sheet(ctx.db, ctx.biz, sheet_key)
            payload = {"sheet": sheet_key}
            reason = title_in(t("Delete sheet {s} and its {n} row(s).", "शीट {s} और उसकी {n} लाइनें हटाएँ।",
                                "शीट {s} आणि तिच्या {n} ओळी काढा."), ctx.lang).format(s=title_in(s.title, ctx.lang), n=rows)
        elif kind == "add_column":
            existing = await ctx.sheets()
            sheet_svc.validate_column(p.get("column") or {}, {x.key for x in existing})
            payload = {"sheet": sheet_key, "column": p.get("column")}
            reason = str(p.get("reason") or "Add a column")
        elif kind == "enable_module":
            # Any catalog module, also from another business category ("darzi who also sells cloth").
            m = str(p.get("module") or "")
            if m not in catalog.MODULES:
                raise sheet_svc.SheetError(f"Unknown module '{m}'")
            if m in set(ctx.modules):
                raise sheet_svc.SheetError("This module is already on")
            payload = {"module": m}
            reason = str(p.get("reason") or "") or title_in(t("Turn on {m}", "{m} चालू करें", "{m} सुरू करा"),
                                                            ctx.lang).format(m=title_in(catalog.MODULES[m]["title"], ctx.lang))
        elif kind == "add_sheet":
            existing = await ctx.sheets()
            spec = p.get("spec") or {}
            return [change_json(await self._propose_sheet(ctx, spec, {x.key for x in existing},
                                                          str(p.get("reason") or "New sheet")), ctx.lang)]
        else:
            raise sheet_svc.SheetError(f"Unknown change '{kind}'")
        ctx.note(f"propose:{kind}")
        ch = await self._save(ctx, kind, payload, reason, force=True)
        return [change_json(ch, ctx.lang)]

    async def _propose_sheet(self, ctx: AgentContext, spec: dict, keys: set[str], reason: str) -> ConfigChange:
        clean = sheet_svc.validate_sheet_spec(spec, keys)  # dry run; raises with a readable message
        return await self._save(ctx, "add_sheet", clean, reason, force=True)

    async def _ai_spec(self, ctx: AgentContext, text: str, existing) -> dict:
        system = (
            "You design data sheets for a small Indian business app. Reply with JSON only. Either "
            '{"kind":"add_sheet","reason":str,"sheet":{"key":snake_case,"title":{"en":str,"<lang>":str},'
            '"columns":[{"key":snake_case,"title":{"en":str},"type":"text|number|money|date|enum|phone|bool|link",'
            '"required":bool,"options":[..] (enum only),"target":"<existing sheet key>" (link only)}]}} '
            'or {"kind":"add_column","reason":str,"sheet":"<existing sheet key>","column":{...}}. '
            "Use at most 8 columns, only what the owner's need requires. Never include data rows.")
        prompt = json.dumps({"need": text, "business_type": ctx.biz.persona, "owner_language": ctx.lang,
                             "existing_sheets": [{"key": s.key, "columns": [c["key"] for c in s.columns_json]}
                                                 for s in existing]}, ensure_ascii=False)
        try:
            out = await gemini.json_call(system, prompt)
        except gemini.AiKeyNotSet:
            raise sheet_svc.SheetError(title_in(_HINT["say_like"], ctx.lang))
        except gemini.GeminiError:
            raise sheet_svc.SheetError(title_in(_HINT["busy"], ctx.lang))
        if not isinstance(out, dict):
            raise sheet_svc.SheetError(title_in(_HINT["nothing"], ctx.lang))
        return out

    async def _save(self, ctx: AgentContext, kind: str, payload: dict, reason: str, force: bool = False) -> ConfigChange | None:
        sig = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        prior = await ctx.db.execute(select(ConfigChange).where(ConfigChange.business_id == ctx.biz.id,
                                                                ConfigChange.kind == kind))
        for c in prior.scalars():
            if json.dumps(c.payload_json, sort_keys=True, ensure_ascii=False) == sig:
                # Same suggestion again: keep a pending one; don't re-suggest a rejected one unless asked.
                if c.status == "pending" or (c.status == "rejected" and not force):
                    return c if c.status == "pending" else None
        ch = ConfigChange(business_id=ctx.biz.id, agent=self.name, kind=kind, payload_json=payload, reason=reason[:500])
        ctx.db.add(ch)
        await ctx.db.commit()
        return ch

    async def decide(self, ctx: AgentContext, change_id: str, approve: bool) -> ConfigChange:
        ch = await ctx.db.get(ConfigChange, change_id)
        if ch is None or ch.business_id != ctx.biz.id:
            raise sheet_svc.SheetError("Change not found")
        if ch.status != "pending":
            raise sheet_svc.SheetError(f"Already {ch.status}")
        if approve:
            p = ch.payload_json or {}
            if ch.kind == "enable_module":
                await sheet_svc.apply_enable_module(ctx.db, ctx.biz, p.get("module", ""))
            elif ch.kind == "add_sheet":
                await sheet_svc.apply_add_sheet(ctx.db, ctx.biz, p, origin="ai")
            elif ch.kind == "add_column":
                await sheet_svc.apply_add_column(ctx.db, ctx.biz, p.get("sheet", ""), p.get("column") or {})
            elif ch.kind == "remove_column":
                await sheet_svc.apply_remove_column(ctx.db, ctx.biz, p.get("sheet", ""), p.get("column", ""))
            elif ch.kind == "update_column":
                await sheet_svc.apply_update_column(ctx.db, ctx.biz, p.get("sheet", ""), p.get("column", ""),
                                                    p.get("changes") or {})
            elif ch.kind == "delete_sheet":
                await sheet_svc.apply_delete_sheet(ctx.db, ctx.biz, p.get("sheet", ""))
            else:
                raise sheet_svc.SheetError("Unknown change")
        ctx.note(f"{'apply' if approve else 'reject'}:{ch.kind}")
        ch.status = "applied" if approve else "rejected"
        ch.decided_at = now_ist()
        await ctx.db.commit()
        return ch


def _require_sheet(existing, name: str, lang: str):
    sheet = _find_sheet(existing, name, lang)
    if sheet is None:
        raise sheet_svc.SheetError(f"No sheet called '{name.strip()}'")
    return sheet


def _require_column(sheet, name: str, lang: str) -> dict:
    n = name.strip().lower()
    col = next((c for c in sheet.columns_json or [] if c["key"] == slug(n) or title_in(c["title"], lang).lower() == n
                or title_in(c["title"], "en").lower() == n), None)
    if col is None:
        raise sheet_svc.SheetError(f"No column called '{name.strip()}' in {title_in(sheet.title, lang)}")
    return col


def _find_sheet(existing, name: str, lang: str):
    n = name.strip().lower()
    return next((s for s in existing if s.key == slug(n) or title_in(s.title, lang).lower() == n
                 or title_in(s.title, "en").lower() == n), None)


def _tx(lang: str, n: int) -> str:
    if not n:
        return title_in(t("No changes needed right now.", "अभी कोई बदलाव ज़रूरी नहीं।", "आत्ता बदल गरजेचा नाही."), lang)
    return title_in(t("{n} suggestion(s) to review.", "{n} सुझाव देखने हैं।", "{n} सूचना पाहायच्या आहेत."), lang).format(n=n)


async def pending(ctx: AgentContext) -> list[ConfigChange]:
    rows = await ctx.db.execute(select(ConfigChange).where(ConfigChange.business_id == ctx.biz.id,
                                                           ConfigChange.status == "pending")
                                .order_by(ConfigChange.created_at.desc()))
    return list(rows.scalars())


def change_json(ch: ConfigChange, lang: str) -> dict:
    p = ch.payload_json or {}
    if ch.kind == "enable_module":
        m = catalog.MODULES.get(p.get("module", ""), {})
        title = title_in(m.get("title", {"en": p.get("module", "")}), lang)
        adds = [title_in(catalog.SHEET_TEMPLATES[s]["title"], lang) for s in m.get("sheets", [])]
    elif ch.kind == "add_sheet":
        title = title_in(p.get("title", {}), lang)
        adds = [title_in(c.get("title", {}), lang) for c in p.get("columns", [])]
    elif ch.kind == "add_column":
        title = f"{p.get('sheet', '')} + {title_in((p.get('column') or {}).get('title', {}), lang)}"
        adds = [title_in((p.get("column") or {}).get("title", {}), lang)]
    elif ch.kind == "remove_column":
        title = f"{p.get('sheet', '')} − {p.get('column', '')}"
        adds = []
    elif ch.kind == "update_column":
        changes = p.get("changes") or {}
        title = f"{p.get('sheet', '')} · {p.get('column', '')}"
        adds = [f"{k}: {title_in(v, lang) if isinstance(v, dict) else v}" for k, v in changes.items()]
    elif ch.kind == "delete_sheet":
        title = f"− {p.get('sheet', '')}"
        adds = []
    else:
        title, adds = ch.kind, []
    return {"id": ch.id, "kind": ch.kind, "title": title, "adds": adds, "reason": ch.reason, "status": ch.status,
            "payload": p, "agent": ch.agent}
