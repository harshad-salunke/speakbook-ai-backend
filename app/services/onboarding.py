"""Onboarding by voice or tap: parse what the owner said for each step, then build the business
(profile JSON, registers, skills with 5 pinned) in one call."""

import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Business, Register, Skill
from app.services import ai, gemini
from app.services.lang import detect_languages
from app.services.personas import (SKILLS, SPEAKY_SKILL, build_profile, detect_persona, extract_business_name,
                                   title_in)

STATES = [
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh", "Goa", "Gujarat", "Haryana",
    "Himachal Pradesh", "Jharkhand", "Karnataka", "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur",
    "Meghalaya", "Mizoram", "Nagaland", "Odisha", "Punjab", "Rajasthan", "Sikkim", "Tamil Nadu", "Telangana",
    "Tripura", "Uttar Pradesh", "Uttarakhand", "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli and Daman and Diu", "Delhi", "Jammu and Kashmir", "Ladakh", "Lakshadweep", "Puducherry",
]
STATE_ALIASES = {
    "महाराष्ट्र": "Maharashtra", "maharashtra": "Maharashtra", "गुजरात": "Gujarat", "राजस्थान": "Rajasthan",
    "उत्तर प्रदेश": "Uttar Pradesh", "up": "Uttar Pradesh", "बिहार": "Bihar", "मध्य प्रदेश": "Madhya Pradesh",
    "mp": "Madhya Pradesh", "कर्नाटक": "Karnataka", "तमिलनाडु": "Tamil Nadu", "tamilnadu": "Tamil Nadu",
    "केरल": "Kerala", "पंजाब": "Punjab", "हरियाणा": "Haryana", "दिल्ली": "Delhi", "गोवा": "Goa",
    "बंगाल": "West Bengal", "bengal": "West Bengal", "ओडिशा": "Odisha", "orissa": "Odisha", "तेलंगाना": "Telangana",
    "आंध्र": "Andhra Pradesh", "asam": "Assam", "असम": "Assam", "झारखंड": "Jharkhand", "छत्तीसगढ़": "Chhattisgarh",
    "kashmir": "Jammu and Kashmir", "कश्मीर": "Jammu and Kashmir", "उत्तराखंड": "Uttarakhand",
}
CITY_STATE = {
    "pune": "Maharashtra", "mumbai": "Maharashtra", "nashik": "Maharashtra", "nagpur": "Maharashtra",
    "aurangabad": "Maharashtra", "kolhapur": "Maharashtra", "satara": "Maharashtra", "solapur": "Maharashtra",
    "पुणे": "Maharashtra", "मुंबई": "Maharashtra", "नाशिक": "Maharashtra", "नागपूर": "Maharashtra",
    "ahmedabad": "Gujarat", "surat": "Gujarat", "jaipur": "Rajasthan", "lucknow": "Uttar Pradesh",
    "kanpur": "Uttar Pradesh", "varanasi": "Uttar Pradesh", "patna": "Bihar", "bhopal": "Madhya Pradesh",
    "indore": "Madhya Pradesh", "bengaluru": "Karnataka", "bangalore": "Karnataka", "chennai": "Tamil Nadu",
    "madurai": "Tamil Nadu", "hyderabad": "Telangana", "kolkata": "West Bengal", "bhubaneswar": "Odisha",
    "kochi": "Kerala", "ludhiana": "Punjab", "amritsar": "Punjab", "guwahati": "Assam", "ranchi": "Jharkhand",
    "raipur": "Chhattisgarh", "dehradun": "Uttarakhand", "srinagar": "Jammu and Kashmir", "jammu": "Jammu and Kashmir",
    "delhi": "Delhi", "दिल्ली": "Delhi", "lakhnau": "Uttar Pradesh", "लखनऊ": "Uttar Pradesh", "पटना": "Bihar",
}
_NAME_RE = re.compile(r"(?:mera naam|my name is|naam|name is|i am|main|मेरा नाम|माझे नाव|माझं नाव|नाम|नाव)\s+([^\s,.।]+(?:\s+[^\s,.।]+)?)",
                      re.IGNORECASE)
_NAME_STOP = {"hai", "है", "आहे", "hoon", "hun", "हूँ", "हूं", "ji", "जी", "and", "aur"}


def parse_name(text: str) -> str:
    m = _NAME_RE.search(text)
    raw = m.group(1) if m else text
    words = [w for w in re.split(r"\s+", raw.strip(" .,।")) if w and w.lower() not in _NAME_STOP]
    name = " ".join(words[:2])
    return name[:1].upper() + name[1:] if name.isascii() else name


def parse_place(text: str) -> dict:
    parts = [p.strip(" .") for p in re.split(r"[,।]| mein | में | मध्ये ", text) if p.strip(" .")]
    state = ""
    low = text.lower()
    for s in STATES:
        if s.lower() in low:
            state = s
    if not state:
        for alias, s in STATE_ALIASES.items():
            if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", low):
                state = s
    city = ""
    for p in parts:
        if p.lower() not in (state.lower(), *[a for a, s in STATE_ALIASES.items() if s == state]):
            city = p
            break
    if not state and city.lower() in CITY_STATE:
        state = CITY_STATE[city.lower()]
    return {"city": city.title() if city.isascii() else city, "district": "", "state": state}


async def parse_step(field: str, text: str) -> dict:
    """Rules first; Gemini only when the rules found nothing useful."""
    out: dict = {}
    if field == "name":
        out["name"] = parse_name(text)
    elif field == "business":
        out["business_type"] = detect_persona(text) or ""
        out["business_name"] = extract_business_name(text)
        if not out["business_type"]:
            out["business_type"] = "custom"
            out["needs_daily_words"] = True
    elif field == "place":
        out = parse_place(text)
    elif field == "languages":
        out["languages"] = detect_languages(text)
    elif field == "daily_words":
        out["daily_words"] = text
    empty = not any(v for k, v in out.items() if k != "needs_daily_words") or out.get("business_type") == "custom"
    if empty and field in ("name", "business", "place"):
        try:
            g = await ai.parse_onboarding(field, text)
            if field == "name" and g.get("name"):
                out["name"] = g["name"]
            if field == "business":
                if g.get("business_type") and g["business_type"] != "custom":
                    out["business_type"] = g["business_type"]
                    out.pop("needs_daily_words", None)
                out["business_name"] = out.get("business_name") or g.get("business_name") or ""
            if field == "place":
                out = {k: out.get(k) or g.get(k) or "" for k in ("city", "district", "state")}
        except gemini.GeminiError:
            pass
    return out


async def create_business(db: AsyncSession, owner_id: str, data: dict) -> Business:
    persona = data.get("business_type") or "custom"
    langs = [l for l in (data.get("languages") or []) if l] or ["hi"]
    if persona == "custom":
        profile = build_profile("custom", data.get("daily_words") or "")
        if data.get("custom_text") or data.get("daily_words"):
            try:
                g = await ai.custom_profile(data.get("custom_text") or "", data.get("daily_words") or "", langs[0])
                regs = []
                for r in g.get("registers", [])[:5]:
                    base = build_profile("kirana")["registers"][0] if r.get("kind") == "ledger" else None
                    spec = dict(base or {})
                    spec.update({"key": r.get("key") or "register", "kind": r.get("kind") or "money",
                                 "title": r.get("title") or {"en": r.get("key", "")}, "words": r.get("words") or [],
                                 "icon": r.get("icon") or "edit_note"})
                    spec.setdefault("fields", [{"key": "amount", "type": "money", "min": 1, "max": 10_000_000}])
                    spec.setdefault("big_figure", "today_total")
                    if spec["kind"] == "quantity":
                        spec.setdefault("items", [])
                    regs.append(spec)
                if regs:
                    profile["registers"] = regs
                    profile["title"] = g.get("title") or profile["title"]
                    profile["examples"] = g.get("examples") or profile["examples"]
            except gemini.GeminiError:
                pass  # words-based profile stays
    else:
        profile = build_profile(persona)
    biz = Business(owner_id=owner_id, name=(data.get("business_name") or "").strip() or title_in(profile["title"], langs[0]),
                   persona=persona, languages=langs, owner_name=(data.get("owner_name") or "").strip(),
                   city=data.get("city") or "", district=data.get("district") or "", state=data.get("state") or "",
                   phone=data.get("phone") or "", upi_id=data.get("upi_id") or "", profile_json=profile)
    db.add(biz)
    await db.flush()
    for i, spec in enumerate(profile["registers"]):
        db.add(Register(business_id=biz.id, key=spec["key"], kind=spec["kind"], title=title_in(spec["title"], langs[0]),
                        fields_json=spec, settings_json=dict(spec.get("default_settings") or {}), position=i))
    pinned = profile.get("pinned", [])[:5]
    # Speaky is always bubble slot 1; the persona's own pins follow from slot 2.
    db.add(system_skill(biz.id, langs[0]))
    for key in dict.fromkeys(profile.get("skills", [])):
        s = SKILLS.get(key)
        if not s:
            continue
        db.add(Skill(business_id=biz.id, key=key, name=title_in(s["name"], langs[0]), icon=s["icon"],
                     triggers=s["triggers"], recipe_json={**s["recipe"], "description": s["description"],
                                                          "names": s["name"], "library": True},
                     pinned_slot=pinned.index(key) + 2 if key in pinned else None))
    await db.commit()
    await db.refresh(biz)
    # Business-adaptive configuration: modules + sheets for this business type.
    from app.services import catalog, sheets

    extra = [m for m in data.get("modules") or [] if m in catalog.MODULES]  # unknown keys are ignored
    if extra:  # U2: "Do you also sell material?" answered at setup
        await sheets.configure(db, biz, [*catalog.business_type(persona)["essential"], *extra])
    else:
        await sheets.configure(db, biz)
    await db.refresh(biz)
    return biz


def system_skill(biz_id: str, lang: str) -> Skill:
    s = SPEAKY_SKILL
    return Skill(business_id=biz_id, key=s["key"], name=title_in(s["name"], lang), icon=s["icon"], triggers=s["triggers"],
                 recipe_json={**s["recipe"], "description": s["description"], "names": s["name"], "library": True,
                              "system": True}, pinned_slot=1, is_system=1)
