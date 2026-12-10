"""Finale persona profiles: backend/profiles/<persona>.json.

Each file holds what makes a business type different: `capabilities` (every screen, tab, home
card, bubble action and tool checks these flags), the business-tab label, people words, units,
the starter catalog with aliases (Hindi, Marathi, English and Hinglish), rate card / rate chart,
validation ranges, document kinds, insight rules and example phrases. The code stays generic:
nothing here is `if persona == ...` in a widget.

Every business type can be created (DECISIONS D13). The four focus types (FOCUS) have a file here
and come first in onboarding; the others (OTHERS, incl. the AI-built "custom" notebook) get their
capabilities from their own registers (derived_caps).
"""

import copy
import json
import re
from functools import lru_cache
from pathlib import Path


PROFILE_DIR = Path(__file__).resolve().parents[2] / "profiles"
# The focus business types: full profiles (capabilities, catalog, documents, insight rules).
FOCUS = ("kirana", "tailor", "contractor", "dairy")
ACTIVE = FOCUS  # kept for callers (demo data, seed script)
OTHERS = ("salon", "medical", "tuition", "household", "restaurant", "custom")

NO_CAPS = {k: False for k in ("stock", "purchase_scan", "sale_deducts_stock", "customer_credit", "supplier_payable",
                              "orders_with_measurements", "labour_attendance", "sites", "milk_collection",
                              "quotation", "appointments")}


@lru_cache
def units() -> dict[str, list[str]]:
    return json.loads((PROFILE_DIR / "_units.json").read_text(encoding="utf-8"))


@lru_cache
def _load(persona: str) -> dict:
    f = PROFILE_DIR / f"{persona}.json"
    if not f.exists():
        return {}
    return json.loads(f.read_text(encoding="utf-8"))


def finale(persona: str) -> dict:
    """The persona's finale profile (a deep copy, safe to change)."""
    return copy.deepcopy(_load(persona))


def is_active(persona: str) -> bool:
    """Every business type can be created (others, and the AI-built "custom" notebook, too)."""
    return True


def is_focus(persona: str) -> bool:
    return persona in FOCUS


def enrich(profile: dict, persona: str) -> dict:
    """Merge the finale profile into a personas.build_profile() result (registers stay)."""
    f = finale(persona)
    for key in ("capabilities", "business_tab", "words", "people_roles", "doc_kinds", "default_doc", "stock_register",
                "stock_out_on", "rate_card", "rate_card_aliases", "rate_chart", "catalog", "validation",
                "insight_rules", "default_wage", "payment_day"):
        if key in f:
            profile[key] = f[key]
    ex = f.get("examples") or {}
    if ex:
        base = profile.get("examples") or {}
        profile["examples"] = {lang: list(dict.fromkeys([*(base.get(lang) or []), *ex.get(lang, [])]))
                               for lang in set(base) | set(ex)}
    return profile  # types without a file get capabilities from their registers (derived_caps)


def of(biz) -> dict:
    """The effective finale profile of a business: its stored profile_json merged over the file
    (businesses created before the finale have no capabilities stored)."""
    stored = dict(biz.profile_json or {})
    f = finale(biz.persona)
    out = {**f, **{k: v for k, v in stored.items() if k not in ("capabilities",)}}
    caps = dict(NO_CAPS)
    if not f:
        caps.update(derived_caps(stored))
        if caps.get("stock") and "business_tab" not in out:
            out["business_tab"] = {"key": "stock", "icon": "inventory_2",
                                   "label": {"en": "Stock", "hi": "स्टॉक", "mr": "माल"}}
    caps.update(f.get("capabilities") or {})
    caps.update(stored.get("capabilities") or {})
    from app.services import catalog  # modules the owner enabled on top of the type (PLAN U1)

    caps.update(catalog.module_capabilities(biz.persona, list(stored.get("modules") or [])))
    out["capabilities"] = caps
    return out


def derived_caps(profile: dict) -> dict:
    """Types without a finale profile (salon, medical, AI-built custom...): flags from their own
    registers, so stock, scan, bills and Paisa still work where they make sense."""
    regs = profile.get("registers") or []
    stock = any(r.get("kind") == "quantity" and not r.get("daily") for r in regs)
    ledger = any(r.get("kind") == "ledger" for r in regs)
    return {"stock": stock, "purchase_scan": stock, "sale_deducts_stock": stock, "customer_credit": ledger,
            "supplier_payable": ledger,
            "orders_with_measurements": any(r.get("kind") == "measure" for r in regs) and any(r.get("kind") == "order" for r in regs),
            "labour_attendance": False, "milk_collection": any(r.get("kind") == "collection" for r in regs)}


def of_persona_speaky_mode(persona: str) -> str | None:
    """The type's default Speaky mode (D41), if its preset names one."""
    return _load(persona).get("speaky_mode")


def of_persona_home(persona: str) -> list | None:
    """The Home section order a type's preset asks for (PLAN U2), if any."""
    return _load(persona).get("home")


def caps(biz) -> dict:
    return of(biz)["capabilities"]


def can(biz, flag: str) -> bool:
    return bool(caps(biz).get(flag))


# ── units ─────────────────────────────────────────────────────────────────────────────────
def unit_of(word: str) -> str:
    """'kilo' -> 'kg', 'बोरी' -> 'bag'. Unknown words are returned as given (lower case)."""
    w = str(word or "").strip().lower().strip(".")
    if not w:
        return ""
    for canon, syns in units().items():
        if w == canon.lower() or w in syns:
            return canon
    return w


# ── rate card (tailor) and rate chart (dairy) ─────────────────────────────────────────────
def rate_card(biz, settings_rates: dict | None = None) -> dict[str, float]:
    p = of(biz)
    card = {str(k).lower(): float(v) for k, v in (p.get("rate_card") or {}).items()}
    card.update({str(k).lower(): float(v) for k, v in (settings_rates or {}).items() if v not in (None, "")})
    return card


def garment_key(biz, name: str) -> str:
    n = str(name or "").strip().lower()
    aliases = {k.lower(): v for k, v in (of(biz).get("rate_card_aliases") or {}).items()}
    return aliases.get(n, n)


def rate_chart(biz, override: list | None = None) -> list[dict]:
    rows = override if override else (of(biz).get("rate_chart") or [])
    clean = []
    for r in rows:
        try:
            clean.append({"fat": float(r["fat"]), "rate": float(r["rate"])})
        except (KeyError, TypeError, ValueError):
            continue
    return sorted(clean, key=lambda r: r["fat"])


# Onboarding card colour per type (PLAN U2, K10): the app shows this; its own table is the offline fallback.
TYPE_COLORS = {"kirana": "#E08A00", "tailor": "#C2185B", "contractor": "#6D4C41", "dairy": "#1E88E5",
               "salon": "#8E24AA", "tuition": "#3949AB", "medical": "#00897B", "household": "#43A047",
               "restaurant": "#D84315"}


def business_types_json() -> list[dict]:
    """Onboarding step 2: every type is selectable; the 4 focus types come first."""
    from app.services import catalog
    from app.services.personas import PERSONAS

    out = []
    for key in (*FOCUS, *OTHERS):
        p = PERSONAS.get(key)
        bt = catalog.business_type(key)
        out.append({"key": key, "title": p["title"] if p else {"en": "Other", "hi": "दूसरा", "mr": "इतर"},
                    "icon": p["icon"] if p else "more_horiz", "active": True, "focus": key in FOCUS,
                    "color": TYPE_COLORS.get(key, "#546E7A"),
                    # U2: modules the owner may turn on at setup ("Do you also sell material?")
                    "optional_modules": [{"key": m, "title": catalog.MODULES[m]["title"]}
                                         for m in bt.get("optional", []) if m in catalog.MODULES]})
    return out
