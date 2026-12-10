"""UL (D44): the generated business-term packs (backend/config/lang/*.json) are usable: every value is
written in its language's own script, and no value is left in English. A wrong or half-English entry
is removed (the fallback chain covers it) rather than shown."""

import json
import unicodedata
from pathlib import Path

import pytest

pytestmark = pytest.mark.asyncio
LANG_DIR = Path(__file__).resolve().parents[1] / "config" / "lang"
SCRIPT = {"bn": "BENGALI", "as": "BENGALI", "te": "TELUGU", "ta": "TAMIL", "gu": "GUJARATI", "ur": "ARABIC",
          "ks": "ARABIC", "sd": "ARABIC", "kn": "KANNADA", "or": "ORIYA", "ml": "MALAYALAM", "pa": "GURMUKHI",
          "mai": "DEVANAGARI", "ne": "DEVANAGARI", "kok": "DEVANAGARI", "doi": "DEVANAGARI", "brx": "DEVANAGARI",
          "sa": "DEVANAGARI", "sat": "OL CHIKI", "mni": "MEETEI MAYEK"}


def _in_script(text: str, script: str) -> bool:
    letters = [ch for ch in text if ch.isalpha()]
    return bool(letters) and all(script in unicodedata.name(ch, "") for ch in letters)


async def test_every_pack_entry_is_in_its_own_script():
    files = sorted(LANG_DIR.glob("*.json"))
    assert {f.stem for f in files} == set(SCRIPT)  # the 20 languages we do not write by hand
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        assert data["status"] in ("draft", "reviewed")
        import re

        bad = {en: t for en, t in data["strings"].items()
               if not _in_script(re.sub(r"\{[^}]*\}", "", t), SCRIPT[f.stem])
               or set(re.findall(r"\{[^}]*\}", en)) != set(re.findall(r"\{[^}]*\}", t))}
        assert not bad, f"{f.stem}: {bad}"


async def test_packs_fill_the_config_in_every_language(client, auth):
    """With the packs, a dairy's terms are in Tamil / Bengali / Urdu…, and what is still missing is listed."""
    from tests.test_flows import onboard

    await onboard(client, auth, business_type="dairy")
    for code in ("ta", "bn", "ur", "mni"):
        cfg = (await client.get("/v1/config", params={"lang": code}, headers=auth)).json()
        filled = [k for k, v in cfg["terms"].items() if _in_script(v, SCRIPT[code])]
        assert len(filled) >= len(cfg["terms"]) - len(cfg["untranslated"]) and len(filled) > len(cfg["terms"]) // 2, code


async def test_speaky_phrase_packs_cover_every_language():
    """Speaky speaks every one of the 23 languages: built-in packs plus shipped ones (own script,
    placeholders kept, no digits); a missing phrase falls back to Hindi, never to a key."""
    import re

    from app.services import speaky_lang
    from app.services.lang import all_packs

    for code in [p["code"] for p in all_packs()]:
        assert code in speaky_lang.PACKS or (speaky_lang.SHIPPED_DIR / f"{code}.json").exists(), code
    for f in sorted(speaky_lang.SHIPPED_DIR.glob("*.json")):
        phrases = json.loads(f.read_text(encoding="utf-8"))["phrases"]
        for key, text in phrases.items():
            src = speaky_lang.PACKS["hi"][key]
            assert speaky_lang._valid(src, text), (f.stem, key)
            assert _in_script(re.sub(r"\{[^}]*\}|UPI", "", text), SCRIPT[f.stem]), (f.stem, key, text)
    ur = speaky_lang.pack("ur")
    some = next(k for k in speaky_lang.PACKS["hi"] if k in json.loads(
        (speaky_lang.SHIPPED_DIR / "ur.json").read_text(encoding="utf-8"))["phrases"])
    assert _in_script(re.sub(r"\{[^}]*\}|UPI", "", ur[some]), "ARABIC")


@pytest.mark.parametrize("said", ["শুক্রবারের মধ্যে চাই", "શુક્રવારે જોઈએ", "ਸ਼ੁੱਕਰਵਾਰ ਤੱਕ", "வெள்ளிக்கிழமைக்குள்",
                                  "శుక్రవారం లోపు", "ಶುಕ್ರವಾರದೊಳಗೆ", "വെള്ളിയാഴ്ചയ്ക്കുള്ളിൽ", "ଶୁକ୍ରବାର ସୁଦ୍ଧା",
                                  "جمعہ تک", "Friday tak", "शुक्रवार तक"])
async def test_delivery_day_in_every_language(said):
    """D44: 'by Friday' in each language gives the coming Friday (tailor orders, Speaky intake)."""
    from datetime import date

    from app.services import calc
    from app.services.finale_voice import _due_from

    due = _due_from(said)
    assert due and date.fromisoformat(due).weekday() == 4, said
    assert due > calc.now_ist().date().isoformat()


@pytest.mark.parametrize("said", ["రమేష్", "रमेश", "রমেশ", "ரமேஷ்", "رمیش", "ರಮೇಶ್", "ਰਮੇਸ਼", "રમેશ", "ରମେଶ", "രമേശ്"])
async def test_a_name_said_in_any_script_finds_the_person(said):
    """D44: a customer saved as 'Ramesh' is found when the owner says the name in any Indian script."""
    from app.models import Person
    from app.services import store

    people = [Person(name="Ramesh"), Person(name="Suresh"), Person(name="Mahesh")]
    assert [p.name for p in store.match_people(said, people)][:1] == ["Ramesh"], said


async def test_tamil_s_and_other_names():
    from app.models import Person
    from app.services import store

    people = [Person(name="Suresh"), Person(name="Lakshmi"), Person(name="Ramesh")]
    assert store.match_people("சுரேஷ்", people)[0].name == "Suresh"
    assert store.match_people("লক্ষ্মী", people)[0].name == "Lakshmi"


async def test_balance_asked_in_telugu_for_a_latin_name(client, auth):
    """End to end (no AI): the customer was saved in Latin letters, the owner asks in Telugu script."""
    from tests.test_flows import onboard, say

    await onboard(client, auth, business_type="kirana", languages=["en"])
    s = {"id": ""}
    await say(client, auth, "Ramesh 300 udhaar", s)
    people = (await client.get("/v1/people", headers=auth)).json()["people"]
    from app.models import Person
    from app.services import store

    assert store.match_people("రమేష్", [Person(name=p["name"]) for p in people])[0].name == "Ramesh"


async def test_reply_language_follows_the_language_just_spoken():
    """Live eval: Telugu turn, then a Tamil question → Tamil reply, not Telugu; an explicit request wins."""
    from app.services.brain import sticky_language_fix
    from app.services.lang import script_language

    assert script_language("ரமேஷ் எவ்வளவு பாக்கி?") == "ta" and script_language("रमेश कितना?") is None
    history = [{"reply": "రమేష్ ₹300 బాకీ ఉన్నారు."}]
    assert sticky_language_fix("ரமேஷ் எவ்வளவு பாக்கி?", "te", history) == "ta"  # sticky: fixed
    assert sticky_language_fix("ரமேஷ் எவ்வளவு பாக்கி? இந்தியில் சொல்லு", "hi", history) == "hi"  # asked for Hindi
    assert sticky_language_fix("ரமேஷ் எவ்வளவு பாக்கி?", "ta", history) == "ta"
    assert sticky_language_fix("Ramesh ka balance", "te", history) == "te"  # Latin script: no guess
    assert sticky_language_fix("ਸਤ ਸ੍ਰੀ ਅਕਾਲ ਜੀ", "hi", []) == "pa"  # first turn too
    assert sticky_language_fix("ਹਿੰਦੀ ਵਿੱਚ ਦੱਸੋ", "hi", []) == "hi"  # "tell me in Hindi", said in Punjabi


async def test_mixed_script_lead_in_is_dropped():
    from app.services.brain import _in_language_script

    assert _in_language_script("ਸਤ ਸ੍ਰੀ ਅਕਾਲ ਜੀ!", "pa")
    assert not _in_language_script("ਸਤ ਸ੍ਰੀ ਅਕਾਲ ਜੀ! ਦੱਸੋ, ਮ मैं आपकी क्या मदद कर सकता हूँ?", "pa")
    assert _in_language_script("Good morning!", "en") and _in_language_script("", "hi")
    assert _in_language_script("नमस्ते Ramesh जी!", "hi")  # a Latin name inside Hindi is fine


async def test_dashboard_kpis_in_the_owners_language(client, auth):
    """D44: a Tamil owner's business dashboard names its KPIs in Tamil (from the pack), not English."""
    from tests.test_flows import onboard, say

    await onboard(client, auth, business_type="kirana", languages=["ta"])
    await say(client, auth, "Ramesh 300 udhaar", {"id": ""})
    data = (await client.get("/v1/insights", params={"period": "month"}, headers=auth)).json()
    labels = [k["label"] for k in data["kpis"]]
    assert labels and sum(_in_script(l, "TAMIL") for l in labels) >= len(labels) - 1, labels
