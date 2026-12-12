"""Business configuration resolver (PLAN M7 U1, docs/business-configuration.md §2.3).

One answer to "what is this business and what can it do": `resolve(biz)` merges the type preset
(profiles/<type>.json, or capabilities derived from registers), the modules the business has on
(profile_json.modules, catalog.MODULES), and the owner's choices into a `BusinessConfig`. Consumers
read the config, never `biz.persona` (rule 6).

Languages (DECISIONS D44): every business string is a `{lang: text}` map. We write hi / mr / en;
the other 20 languages come from reviewed language packs in backend/config/lang/<code>.json
(`{"status": "draft|reviewed", "strings": {english: text}}`, built by scripts/build_language_packs.py).
`text_in` follows one fallback chain for all of them: the language itself → its pack → its base
language (Hindi for Hindi-like languages) → English. What fell back is reported, never hidden.
"""

import hashlib
import json
import logging
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from app.services import catalog, profiles
from app.services.messages import base_lang
from app.services.personas import PERSONAS, t

log = logging.getLogger("speakbook")

LANG_DIR = Path(__file__).resolve().parents[2] / "config" / "lang"

# People in the books by what they are to the business (contact types, not app users: D42).
PERSON_ROLES: dict[str, dict] = {
    "customer": t("Customer", "ग्राहक", "ग्राहक"),
    "supplier": t("Supplier", "सप्लायर", "पुरवठादार"),
    "client": t("Client", "क्लाइंट", "क्लायंट"),
    "worker": t("Worker", "मज़दूर", "मजूर"),
    "farmer": t("Farmer", "किसान", "शेतकरी"),
    "buyer": t("Buyer", "खरीदार", "खरेदीदार"),
}
# Home sections the app knows (app/lib/screens/home_screen.dart), in today's default order (Kirana's).
HOME_SECTIONS = ("shop", "khata_split", "insights", "speaky", "quick_tiles", "guardian", "today", "bubble_prompt",
                 "attention", "books", "quick_questions", "recent", "trade")
# The app's five bottom-nav slots; slot 4 is the business tab of the type (Stock, Orders, Sites, Doodh).
NAV_FIXED = ("home", "people", "mic", None, "money")


@lru_cache
def language_pack(code: str) -> dict[str, str]:
    """English text → text in `code` (empty when no pack is built yet)."""
    f = LANG_DIR / f"{code}.json"
    if not f.exists():
        return {}
    data = json.loads(f.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in (data.get("strings") or {}).items() if str(v).strip()}


def text_in(d: dict | str | None, lang: str) -> tuple[str, str]:
    """(text, source) for one string in `lang`; source is lang | pack | base | en | any | none."""
    if isinstance(d, str):
        return d, lang
    d = d or {}
    if d.get(lang):
        return d[lang], lang
    en = d.get("en") or ""
    if en and language_pack(lang).get(en):
        return language_pack(lang)[en], "pack"
    base = base_lang(lang)
    if base != lang and d.get(base):
        return d[base], "base"
    if en:
        return en, "en"
    first = next((v for v in d.values() if v), "")
    return first, "any" if first else "none"


@dataclass
class BusinessConfig:
    persona: str
    primary_language: str
    languages: list[str]
    modules: list[str]
    capabilities: dict[str, bool]
    terms: dict[str, dict]            # key → {lang: text}
    business_tab: dict | None
    nav: list[str]
    people_roles: list[str]
    documents: dict
    lens: dict
    version: str = ""
    focus: bool = False
    speaky_mode: str = "retail_counter"  # the owner's Speaky setting, else the preset (speaky.speaky_mode)

    def can(self, flag: str) -> bool:
        return bool(self.capabilities.get(flag))

    def term(self, key: str, lang: str | None = None) -> str:
        return text_in(self.terms.get(key), lang or self.primary_language)[0]

    def localized(self, lang: str | None = None) -> tuple[dict[str, str], list[str]]:
        """Every term in `lang`, and the keys that are not in that language yet (fallbacks)."""
        lang = lang or self.primary_language
        out, missing = {}, []
        for k, v in self.terms.items():
            text, src = text_in(v, lang)
            out[k] = text
            if src not in (lang, "pack") and lang not in ("hi", "en"):
                missing.append(k)
        return out, sorted(missing)


def resolve(biz) -> BusinessConfig:
    p = profiles.of(biz)
    persona = biz.persona or "custom"
    langs = list(biz.languages or ["hi"])
    modules = list((biz.profile_json or {}).get("modules") or [])
    tab = p.get("business_tab") or None
    terms: dict[str, dict] = {}
    title = (PERSONAS.get(persona) or {}).get("title") or (biz.profile_json or {}).get("title")
    if title:
        terms["business_type"] = title
    if tab and tab.get("label"):
        terms["business_tab"] = tab["label"]
    for k, v in (p.get("words") or {}).items():
        terms[f"word.{k}"] = v
    roles = list(p.get("people_roles") or ["customer"])
    for r in roles:
        terms[f"role.{r}"] = PERSON_ROLES.get(r) or {"en": r}
    for m in modules:
        if m in catalog.MODULES:
            terms[f"module.{m}"] = catalog.MODULES[m]["title"]
    lens = catalog.insight_lens(persona)
    for k, v in (lens.get("labels") or {}).items():
        terms[f"kpi.{k}"] = v
    nav = [slot or ((tab or {}).get("key") or "registers") for slot in NAV_FIXED]
    cfg = BusinessConfig(
        persona=persona, primary_language=langs[0], languages=langs, modules=modules,
        capabilities=dict(p["capabilities"]), terms=terms, business_tab=tab, nav=nav, people_roles=roles,
        documents={"kinds": list(p.get("doc_kinds") or []), "default": p.get("default_doc")},
        lens={"headline": lens.get("headline", []), "income": lens.get("income", True)},
        focus=profiles.is_focus(persona))
    from app.services.speaky import speaky_mode

    cfg.speaky_mode = speaky_mode(biz)
    body = json.dumps(asdict(cfg), ensure_ascii=False, sort_keys=True, default=str)
    cfg.version = hashlib.sha1(body.encode()).hexdigest()[:12]
    return cfg


def config_json(cfg: BusinessConfig, lang: str | None = None) -> dict:
    """GET /v1/config: the resolved config with every term in the owner's language."""
    lang = lang or cfg.primary_language
    terms, missing = cfg.localized(lang)
    if missing:
        # A metric, not user text (rule 5): which config keys still fall back in this language.
        log.info("config: %d terms fall back in %s", len(missing), lang)
    tab = cfg.business_tab
    return {
        "version": cfg.version, "persona": cfg.persona, "focus": cfg.focus, "language": lang,
        "languages": cfg.languages, "modules": [
            {"key": m, "title": terms.get(f"module.{m}", m), "layer": catalog.MODULES[m]["layer"]}
            for m in cfg.modules if m in catalog.MODULES],
        "capabilities": cfg.capabilities, "terms": terms, "untranslated": missing,
        "business_tab": {**tab, "title": terms.get("business_tab", "")} if tab else None,
        "nav": cfg.nav, "people_roles": [{"key": r, "label": terms[f"role.{r}"]} for r in cfg.people_roles],
        "documents": cfg.documents, "lens": cfg.lens,
        # U2: what the app's screens follow (no persona checks in Dart).
        # New bill: the stock cart where a sale takes items out of the stock tab, else the voice sheet.
        "billing": {"default_doc": cfg.documents.get("default"),
                    "entry": "cart" if cfg.can("sale_deducts_stock") and (tab or {}).get("key") == "stock" else "voice"},
        # Money: the cash drawer (galla) belongs to selling at a counter (the `sales` module), as its tool does.
        "money": {"galla": "sales" in cfg.modules},
        "home": home_order(profiles.of_persona_home(cfg.persona)),
        # Speaky (D41): retail_counter (today's counter) or interpreter (relay both ways)
        "speaky": {"mode": cfg.speaky_mode},
        # What the owner could say in the "New notebook" box: this trade's examples, in their language.
        "notebook_examples": [text_in(e, lang)[0] for e in catalog.notebook_examples(cfg.persona)],
    }


def home_order(preset: list | None) -> list[str]:
    """The preset's Home order, known sections only; any section it leaves out keeps its default place
    at the end, so nothing disappears by accident."""
    first = [k for k in (preset or []) if k in HOME_SECTIONS]
    return list(dict.fromkeys([*first, *HOME_SECTIONS]))


def source_strings() -> list[str]:
    """Every English business string a language pack must cover: type titles, business tabs,
    words, contact types, module titles and KPI labels of every type (scripts/build_language_packs.py)."""
    found: list[dict] = []
    from app.services.personas import build_profile

    for p in PERSONAS.values():
        found.append(p.get("title") or {})
    found.append(build_profile("custom", "").get("title") or {})  # the AI-built notebook's starting title
    for persona in (*profiles.FOCUS, *profiles.OTHERS):
        f = profiles.finale(persona)
        found.append((f.get("business_tab") or {}).get("label") or {})
        found.extend((f.get("words") or {}).values())
    found.extend(PERSON_ROLES.values())
    found.extend(m["title"] for m in catalog.MODULES.values())
    for examples in catalog.NOTEBOOK_EXAMPLES.values():
        found.extend(examples)
    for lens in catalog.INSIGHT_LENSES.values():
        found.extend((lens.get("labels") or {}).values())
    from app.services.personas import MEASURE_FIELDS

    found.extend(f["label"] for f in MEASURE_FIELDS)  # Speaky tailor intake asks for these by name
    # KPI names, insight titles and breakdown headings written in analytics.py as t("English", "Hindi", …)
    import re

    src = (Path(__file__).with_name("analytics.py")).read_text(encoding="utf-8")
    found.extend({"en": m} for m in re.findall(r'\bt\(\s*"([^"]+)",\s*"[^"]+"', src))
    return sorted({d["en"] for d in found if isinstance(d, dict) and d.get("en")})
