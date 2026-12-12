"""Data Management Agent: extracts, validates, matches and saves rows from what the owner
says or types (Wispr Flow dictation arrives as text), documents, invoices and photos.

Extraction only produces drafts. Each draft is validated against the sheet, matched against
existing rows (possible duplicate) and, for text input, checked so that every number in the
draft actually appears in the source. Drafts are saved only after the owner confirms them.
"""

import json
import re

from app.agents.base import Agent, AgentContext, AgentRequest, AgentResult
from app.agents.registry import register
from app.services import gemini, store
from app.services import sheets as sheet_svc
from app.services.personas import title_in

_KV = re.compile(r"(?P<k>[^:=,;\n]+?)\s*[:=]\s*(?P<v>[^,;\n]+)")
MAX_DRAFTS = 50


def _num_key(v) -> str | None:
    try:
        return f"{float(str(v).replace(',', '').replace('₹', '').strip()):g}"
    except ValueError:
        return None


def _numbers(text: str) -> set[str]:
    return {k for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text or "") if (k := _num_key(n))}


@register
class DataManagementAgent(Agent):
    name = "data"
    title = "Data Management Agent"
    description = "Extracts rows from speech, text, documents, invoices and photos; validates, de-duplicates and saves them after confirmation."
    intents = ("data.extract", "data.save", "data.validate", "data.route")
    keywords = ("invoice", "bill photo", "document", "scan", "import", "बिल फोटो", "इनवॉइस")
    priority = 1

    async def handle(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        intent = req.intent or "data.extract"
        if intent == "data.route":
            return await self.route(ctx, req)
        sheet_id = str(req.payload.get("sheet_id") or "")
        try:
            sheet = await sheet_svc.get_sheet(ctx.db, ctx.biz, sheet_id)
        except sheet_svc.SheetError as e:
            return AgentResult(self.name, intent, ok=False, error=str(e))
        if intent == "data.save":
            saved, errors = [], []
            for i, row in enumerate(req.payload.get("rows") or []):
                try:
                    saved.append(await sheet_svc.add_row(ctx.db, ctx.biz, sheet, row, req.source, ctx.user_id))
                except sheet_svc.SheetError as e:
                    errors.append({"index": i, "error": str(e)})
            return AgentResult(self.name, intent, data={"saved": saved, "errors": errors}, ok=not errors)
        if intent == "data.validate":
            drafts = await self.check(ctx, sheet, req.payload.get("rows") or [], source_text="")
            return AgentResult(self.name, intent, data={"drafts": drafts})
        # extract
        image = req.payload.get("image")  # (bytes, mime) set by the API for uploads
        try:
            if image:
                raw = await self.from_image(ctx, sheet, image[0], image[1], req.source)
                source_text = ""
            else:
                raw = await self.from_text(ctx, sheet, req.text)
                source_text = req.text
        except gemini.AiKeyNotSet:
            return AgentResult(self.name, intent, ok=False, error="AI key not set",
                               speak_text="Type rows as 'name: Aata, price: 40' or set up AI to read documents")
        except gemini.GeminiError as e:
            return AgentResult(self.name, intent, ok=False, error=str(e))
        drafts = await self.check(ctx, sheet, raw[:MAX_DRAFTS], source_text)
        return AgentResult(self.name, intent, data={"drafts": drafts, "sheet_id": sheet.id}, needs_approval=True,
                           speak_text=f"{len(drafts)}")

    # ── extraction ────────────────────────────────────────────────────────────────────────
    async def from_text(self, ctx: AgentContext, sheet, text: str) -> list[dict]:
        """'name: Aata, price: 40' lines are parsed by rules; anything else goes to Gemini."""
        cols = _column_lookup(sheet, ctx.lang)
        rows = []
        for line in [ln for ln in re.split(r"\n|;", text or "") if ln.strip()]:
            row = {}
            for m in _KV.finditer(line):
                key = cols.get(m.group("k").strip().lower())
                if key:
                    row[key] = m.group("v").strip()
            if row:
                rows.append(row)
        if rows:
            return rows
        return await self._ai_rows(ctx, sheet, text=text)

    async def from_image(self, ctx: AgentContext, sheet, image: bytes, mime: str, kind: str) -> list[dict]:
        return await self._ai_rows(ctx, sheet, image=image, mime=mime, kind=kind)

    async def _ai_rows(self, ctx: AgentContext, sheet, text: str = "", image: bytes | None = None,
                       mime: str = "image/jpeg", kind: str = "document") -> list[dict]:
        cols = [{"key": c["key"], "type": c["type"], "title": title_in(c["title"], "en"),
                 **({"options": c["options"]} if c.get("options") else {})}
                for c in sheet.columns_json if not c.get("readonly")]
        system = ("Extract table rows for a small-business sheet. Reply with JSON: {\"rows\":[{column_key: value}]}. "
                  "Use only these column keys: " + ", ".join(c["key"] for c in cols) + ". "
                  "Copy values exactly as written in the source. If a value is not in the source, leave the key out. "
                  "Never guess, total, or invent rows. Dates as YYYY-MM-DD.")
        prompt = f"Columns: {cols}\nSource type: {kind}\n" + (f"Source text:\n{text}" if text else "Read the attached image.")
        out = (await gemini.vision_json(system, prompt, image, mime) if image is not None
               else await gemini.json_call(system, prompt))
        rows = out.get("rows") if isinstance(out, dict) else out
        return [r for r in (rows or []) if isinstance(r, dict)]

    # ── which notebook a document belongs in ──────────────────────────────────────────────
    async def route(self, ctx: AgentContext, req: AgentRequest) -> AgentResult:
        """A photo or PDF -> the notebook it most likely belongs in, plus every notebook (best first), so
        the owner confirms the pick or chooses another. Reads nothing into a sheet."""
        intent = "data.route"
        # Every notebook: table and people notebooks take rows; a register takes old pages as entries
        # (the app hands those to the register-page import).
        targets = list(await sheet_svc.sheets(ctx.db, ctx.biz))
        if not targets:
            return AgentResult(self.name, intent, ok=False, error="No notebook takes rows yet")
        image = req.payload.get("image")
        if not image:
            return AgentResult(self.name, intent, ok=False, error="Send a photo or a PDF")
        system = ("You file a small business's document (bill, register page, list, invoice, PDF) into one of the "
                  "owner's notebooks. Reply JSON only: {\"sheet\":\"<notebook key or empty>\",\"reason\":\"<one short "
                  "sentence in the owner's language>\",\"ranked\":[\"<notebook keys, best first>\"]}. Choose only from "
                  "the keys given; pick the notebook whose columns the document's rows would fill. Empty sheet if none fits.")
        prompt = json.dumps({"owner_language": ctx.lang, "notebooks": [
            {"key": s.key, "title": title_in(s.title, "en"),
             "columns": [title_in(c["title"], "en") for c in s.columns_json or [] if not c.get("readonly")]}
            for s in targets]}, ensure_ascii=False)
        try:
            out = await gemini.vision_json(system, prompt, image[0], image[1])
        except gemini.AiKeyNotSet:
            return AgentResult(self.name, intent, ok=False, error="AI key not set")
        except gemini.GeminiError as e:
            return AgentResult(self.name, intent, ok=False, error=str(e))
        out = out if isinstance(out, dict) else {}
        by_key = {s.key: s for s in targets}
        pick = by_key.get(str(out.get("sheet") or ""))  # only a real notebook of this business
        ranked = [k for k in [pick.key if pick else "", *[str(k) for k in out.get("ranked") or []]] if k in by_key]
        order = list(dict.fromkeys(ranked + [s.key for s in targets]))
        return AgentResult(self.name, intent, data={
            "sheet": sheet_svc.sheet_json(pick, ctx.lang) if pick else None,
            "reason": str(out.get("reason") or "")[:200] if pick else "",
            "candidates": [sheet_svc.sheet_json(by_key[k], ctx.lang) for k in order],
        })

    # ── validation + matching ─────────────────────────────────────────────────────────────
    async def check(self, ctx: AgentContext, sheet, rows: list[dict], source_text: str) -> list[dict]:
        existing = await sheet_svc.rows_json(ctx.db, ctx.biz, sheet) if sheet.source != "register" else []
        nums = _numbers(source_text) if source_text else None
        out = []
        for raw in rows:
            known = {k: v for k, v in raw.items() if any(c["key"] == k for c in sheet.columns_json)}
            draft = {"values": known, "errors": [], "warnings": [], "duplicate_of": None, "valid": False}
            try:
                draft["clean"] = await sheet_svc.validate_row(ctx.db, ctx.biz, sheet, known)
                draft["valid"] = True
            except sheet_svc.SheetError as e:
                draft["errors"].append(str(e))
            if nums is not None:
                for c in sheet.columns_json:
                    v = known.get(c["key"])
                    if c["type"] in ("number", "money") and v not in (None, "") and _num_key(v) not in nums:
                        draft["warnings"].append(f"{c['key']}={v} is not in what you said; check it")
                        draft["valid"] = False
            label = sheet_svc.label_of(sheet.columns_json, known)
            if label:
                best = max(existing, key=lambda r: store.name_score(label, sheet_svc.label_of(sheet.columns_json, r["values"])),
                           default=None)
                if best and store.name_score(label, sheet_svc.label_of(sheet.columns_json, best["values"])) >= 0.9:
                    draft["duplicate_of"] = best["id"]
                    draft["warnings"].append(f"'{label}' may already exist")
            out.append(draft)
        return out


def _column_lookup(sheet, lang: str) -> dict[str, str]:
    m = {}
    for c in sheet.columns_json:
        if c.get("readonly"):
            continue
        m[c["key"]] = c["key"]
        m[c["key"].replace("_", " ")] = c["key"]
        for v in (c.get("title") or {}).values():
            m[str(v).strip().lower()] = c["key"]
    return m
