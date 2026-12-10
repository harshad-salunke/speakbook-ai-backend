"""Sarkari Yojana (Feature F): government schemes for the owner's business type and state.

Seed records hold ONLY what was read on the official page named in `source_url` on
`last_verified_at` (see docs/DECISIONS.md for what could not be verified). A detail that was not
on the page is left empty and the app shows "Official site par dekhein". Records that could not
be verified are stored with verified = 0 and never shown.

Explanations are retrieval, not free generation: the answer is built from the stored record
(and, with AI on, simplified by Gemini under a number guard: every number must already be in
the record). Eligibility is a short rule check that always ends with "the official site / office
decides". SpeakBook never asks for Aadhaar, bank or OTP details.
"""

import hashlib
import logging
import re
import time
from datetime import datetime, timezone

import httpx
from sqlalchemy import select

from app.core.clock import now_ist
from app.core.config import get_settings
from app.models import Business, BusinessSchemeStatus, Scheme, SchemeUpdate
from app.services import gemini
from app.services.messages import base_lang, word
from app.services.numbers import numbers_in
from app.services.turnctx import C

log = logging.getLogger("speakbook")
settings = get_settings()

VERIFIED_ON = "2026-12-08"
SEE_SITE = {"hi": "ऑफिशियल साइट पर देखें", "mr": "अधिकृत साइटवर पहा", "en": "See the official site"}
FINAL_WORD = {"hi": "आख़िरी फ़ैसला ऑफिशियल साइट / दफ़्तर करेगा।", "mr": "अंतिम निर्णय अधिकृत साइट / कार्यालय घेईल.",
              "en": "The final decision is made by the official site / office."}
NO_PRIVATE = {"hi": "SpeakBook कभी आधार, बैंक या OTP नहीं माँगता। आवेदन ऑफिशियल पोर्टल पर ही करें।",
              "mr": "SpeakBook कधीही आधार, बँक किंवा OTP मागत नाही. अर्ज अधिकृत पोर्टलवरच करा.",
              "en": "SpeakBook never asks for Aadhaar, bank or OTP details. Apply only on the official portal."}


def t(en, hi, mr):
    return {"en": en, "hi": hi, "mr": mr}


SEED: list[dict] = [
    {
        "id": "udyam-registration", "verified": 1,
        "name": t("Udyam Registration (MSME)", "उद्यम रजिस्ट्रेशन (MSME)", "उद्यम नोंदणी (MSME)"),
        "aliases": ["udyam", "msme", "उद्यम", "udyog aadhaar"],
        "ministry": "Ministry of Micro, Small and Medium Enterprises",
        "official_url": "https://udyamregistration.gov.in/", "source_url": "https://udyamregistration.gov.in/",
        "business_types": ["kirana", "tailor", "contractor", "dairy"], "states": [],
        "who_can_apply": {"en": ["Enterprises classified by investment and turnover. Micro: investment up to Rs 2.5 crore and turnover up to Rs 10 crore (new definition, as stated on the portal)."],
                          "hi": ["निवेश और टर्नओवर से वर्गीकृत उद्यम। माइक्रो: निवेश 2.5 करोड़ रुपये तक और टर्नओवर 10 करोड़ रुपये तक (पोर्टल पर बताई नई परिभाषा)।"],
                          "mr": ["गुंतवणूक व उलाढालीनुसार वर्गीकृत उद्योग. सूक्ष्म: गुंतवणूक 2.5 कोटी रुपयांपर्यंत व उलाढाल 10 कोटी रुपयांपर्यंत (पोर्टलवरील नवी व्याख्या)."]},
        "benefit": {"en": "Registration is free, paperless and based on self-declaration.",
                    "hi": "रजिस्ट्रेशन मुफ़्त, बिना कागज़ और स्व-घोषणा पर आधारित है।",
                    "mr": "नोंदणी मोफत, कागदविरहित आणि स्व-घोषणेवर आधारित आहे."},
        "documents": {"en": ["No documents need to be uploaded; the portal says the Aadhaar number is sufficient.", "PAN and GSTIN are referenced as required from 01.04.2021."],
                      "hi": ["कोई दस्तावेज़ अपलोड नहीं करना; पोर्टल के अनुसार आधार नंबर काफ़ी है।", "01.04.2021 से PAN और GSTIN ज़रूरी बताए गए हैं।"],
                      "mr": ["कोणतीही कागदपत्रे अपलोड करायची नाहीत; पोर्टलनुसार आधार क्रमांक पुरेसा आहे.", "01.04.2021 पासून PAN व GSTIN आवश्यक सांगितले आहेत."]},
        "how_to_apply": {"en": "Online on udyamregistration.gov.in → New Registration. Informal micro enterprises: udyamassist.gov.in.",
                         "hi": "udyamregistration.gov.in पर ऑनलाइन → New Registration। अनौपचारिक माइक्रो उद्यम: udyamassist.gov.in।",
                         "mr": "udyamregistration.gov.in वर ऑनलाइन → New Registration. अनौपचारिक सूक्ष्म उद्योग: udyamassist.gov.in."},
        "eligibility": {"max_turnover": 100000000},
    },
    {
        "id": "pm-vishwakarma", "verified": 1,
        "name": t("PM Vishwakarma", "पीएम विश्वकर्मा", "पीएम विश्वकर्मा"),
        "aliases": ["vishwakarma", "विश्वकर्मा", "pm vishwakarma", "toolkit"],
        "ministry": "Ministry of Micro, Small and Medium Enterprises",
        "official_url": "https://pmvishwakarma.gov.in/", "source_url": "https://pmvishwakarma.gov.in/",
        "business_types": ["tailor"], "states": [],
        "who_can_apply": {"en": ["An artisan working with hands and tools in the unorganised sector, self-employed, in one of the listed trades — Tailor (Darzi) is listed.",
                                 "Minimum age 18; engaged in the trade on the date of registration.",
                                 "No similar loan (PMEGP, PM SVANidhi, Mudra) in the past 5 years.",
                                 "One member per family; government employees and their families are not eligible."],
                          "hi": ["असंगठित क्षेत्र में हाथ और औज़ारों से काम करने वाला स्व-रोज़गार कारीगर, सूची के किसी ट्रेड में — दर्ज़ी (Tailor) सूची में है।",
                                 "कम से कम 18 साल; रजिस्ट्रेशन के दिन उसी काम में।",
                                 "पिछले 5 साल में ऐसा लोन (PMEGP, PM SVANidhi, मुद्रा) नहीं लिया हो।",
                                 "परिवार से एक सदस्य; सरकारी कर्मचारी और उनका परिवार पात्र नहीं।"],
                          "mr": ["असंघटित क्षेत्रात हात व अवजारांनी काम करणारा स्वयंरोजगार कारागीर, यादीतील व्यवसायात — शिंपी (Darzi) यादीत आहे.",
                                 "किमान वय 18; नोंदणीच्या दिवशी त्याच व्यवसायात.",
                                 "मागील 5 वर्षांत असे कर्ज (PMEGP, PM SVANidhi, मुद्रा) घेतलेले नसावे.",
                                 "कुटुंबातून एक सदस्य; सरकारी कर्मचारी व त्यांचे कुटुंब पात्र नाही."]},
        "benefit": {"en": "Training stipend Rs 500 per day; toolkit incentive Rs 15,000; loans Rs 1 lakh (first tranche) and Rs 2 lakh (second tranche) at 5% interest for the beneficiary; Re 1 per digital transaction (up to 100 a month); certificate, ID card and marketing support.",
                    "hi": "ट्रेनिंग में रोज़ 500 रुपये; औज़ार के लिए 15,000 रुपये; लोन 1 लाख (पहली किस्त) और 2 लाख (दूसरी किस्त), लाभार्थी के लिए 5% ब्याज; हर डिजिटल लेन-देन पर 1 रुपया (महीने में 100 तक); सर्टिफ़िकेट, पहचान पत्र और मार्केटिंग मदद।",
                    "mr": "प्रशिक्षणात रोज 500 रुपये; अवजारांसाठी 15,000 रुपये; कर्ज 1 लाख (पहिला हप्ता) व 2 लाख (दुसरा हप्ता), लाभार्थ्यासाठी 5% व्याज; प्रत्येक डिजिटल व्यवहारावर 1 रुपया (महिन्याला 100 पर्यंत); प्रमाणपत्र, ओळखपत्र व विपणन मदत."},
        "documents": {}, "how_to_apply": {"en": "Register on pmvishwakarma.gov.in (applicant login) or through a Common Service Centre (CSC).",
                                          "hi": "pmvishwakarma.gov.in पर रजिस्टर करें (applicant login) या कॉमन सर्विस सेंटर (CSC) से।",
                                          "mr": "pmvishwakarma.gov.in वर नोंदणी करा (applicant login) किंवा कॉमन सर्व्हिस सेंटर (CSC) मधून."},
        "eligibility": {"min_age": 18, "requires": ["artisan"]},
    },
    {
        "id": "pm-svanidhi", "verified": 1,
        "name": t("PM SVANidhi (street vendors)", "पीएम स्वनिधि (रेहड़ी-पटरी वाले)", "पीएम स्वनिधी (फेरीवाले)"),
        "aliases": ["svanidhi", "swanidhi", "स्वनिधि", "street vendor", "rehdi"],
        "ministry": "Ministry of Housing and Urban Affairs",
        "official_url": "https://pmsvanidhi.mohua.gov.in/", "source_url": "https://pmsvanidhi.mohua.gov.in/",
        "business_types": ["kirana"], "states": [],
        "who_can_apply": {"en": ["Street vendors only, in States/UTs that have notified the rules.", "Vendors identified by the urban local body survey, with a Certificate of Vending / ID card, or a Letter of Recommendation. Vendors from Census Towns are also eligible."],
                          "hi": ["सिर्फ़ रेहड़ी-पटरी वाले (स्ट्रीट वेंडर), उन राज्यों में जिन्होंने नियम अधिसूचित किए हैं।", "नगर निकाय सर्वे में नाम, वेंडिंग सर्टिफ़िकेट / पहचान पत्र, या सिफ़ारिश पत्र वाले। जनगणना कस्बों के वेंडर भी पात्र।"],
                          "mr": ["फक्त फेरीवाले (स्ट्रीट वेंडर), ज्या राज्यांनी नियम अधिसूचित केले आहेत तिथे.", "नगरपालिका सर्वेक्षणात नाव, व्हेंडिंग प्रमाणपत्र / ओळखपत्र किंवा शिफारस पत्र असलेले. जनगणना शहरांतील फेरीवालेही पात्र."]},
        "benefit": {"en": "Loan options shown on the portal: Rs 15,000, Rs 25,000 and Rs 50,000.",
                    "hi": "पोर्टल पर लोन विकल्प: 15,000, 25,000 और 50,000 रुपये।",
                    "mr": "पोर्टलवरील कर्ज पर्याय: 15,000, 25,000 व 50,000 रुपये."},
        "documents": {"en": ["Loan application form", "Certificate of Vending or ID card (if issued)", "Survey reference number", "Letter of Recommendation (if no certificate)", "Mobile number linked to Aadhaar"],
                      "hi": ["लोन आवेदन फ़ॉर्म", "वेंडिंग सर्टिफ़िकेट या पहचान पत्र (अगर मिला है)", "सर्वे रेफ़रेंस नंबर", "सिफ़ारिश पत्र (अगर सर्टिफ़िकेट नहीं)", "आधार से जुड़ा मोबाइल नंबर"],
                      "mr": ["कर्ज अर्ज", "व्हेंडिंग प्रमाणपत्र किंवा ओळखपत्र (मिळाले असल्यास)", "सर्वेक्षण संदर्भ क्रमांक", "शिफारस पत्र (प्रमाणपत्र नसल्यास)", "आधारशी जोडलेला मोबाइल क्रमांक"]},
        "how_to_apply": {"en": "Online on the PM SVANidhi portal (Apply for Loan) or through a Common Service Centre (CSC).",
                         "hi": "PM SVANidhi पोर्टल पर ऑनलाइन (Apply for Loan) या कॉमन सर्विस सेंटर (CSC) से।",
                         "mr": "PM SVANidhi पोर्टलवर ऑनलाइन (Apply for Loan) किंवा कॉमन सर्व्हिस सेंटर (CSC) मधून."},
        "eligibility": {"requires": ["street_vendor"]},
    },
    {
        "id": "pm-sym", "verified": 1,
        "name": t("PM Shram Yogi Maan-dhan (pension)", "पीएम श्रम योगी मानधन (पेंशन)", "पीएम श्रम योगी मानधन (पेन्शन)"),
        "aliases": ["shram yogi", "maandhan", "maan dhan", "मानधन", "pension", "पेंशन", "pm-sym"],
        "ministry": "Ministry of Labour & Employment",
        "official_url": "https://maandhan.in/", "source_url": "https://maandhan.in/",
        "business_types": ["kirana", "tailor", "contractor", "dairy"], "states": [],
        "who_can_apply": {"en": ["Unorganised workers.", "Entry age 18 to 40 years.", "Monthly income up to Rs 15,000."],
                          "hi": ["असंगठित क्षेत्र के कामगार।", "उम्र 18 से 40 साल।", "मासिक आय 15,000 रुपये तक।"],
                          "mr": ["असंघटित क्षेत्रातील कामगार.", "वय 18 ते 40 वर्षे.", "मासिक उत्पन्न 15,000 रुपयांपर्यंत."]},
        "benefit": {"en": "Assured pension of Rs 3,000 per month; voluntary and contributory, with a matching contribution by the Government of India.",
                    "hi": "हर महीने 3,000 रुपये की पक्की पेंशन; अपनी मर्ज़ी से, अंशदान वाली योजना, सरकार बराबर का अंशदान देती है।",
                    "mr": "दर महिना 3,000 रुपयांची हमी पेन्शन; ऐच्छिक व अंशदायी, सरकार तितकेच अंशदान देते."},
        "documents": {}, "how_to_apply": {"en": "Enrol at a Common Service Centre (CSC) or via the maandhan.in portal. Helpline 14434.",
                                          "hi": "कॉमन सर्विस सेंटर (CSC) पर या maandhan.in पोर्टल से नामांकन। हेल्पलाइन 14434।",
                                          "mr": "कॉमन सर्व्हिस सेंटर (CSC) किंवा maandhan.in पोर्टलवरून नोंदणी. हेल्पलाइन 14434."},
        "eligibility": {"min_age": 18, "max_age": 40, "max_monthly_income": 15000},
    },
    {
        "id": "nps-traders", "verified": 1,
        "name": t("National Pension Scheme for Traders", "व्यापारियों के लिए राष्ट्रीय पेंशन योजना", "व्यापाऱ्यांसाठी राष्ट्रीय पेन्शन योजना"),
        "aliases": ["nps traders", "vyapari pension", "व्यापारी पेंशन", "nps"],
        "ministry": "Ministry of Labour & Employment",
        "official_url": "https://maandhan.in/", "source_url": "https://maandhan.in/",
        "business_types": ["kirana", "tailor", "dairy"], "states": [],
        "who_can_apply": {"en": ["Self-employed shop owners, retail owners and other traders (vyapari).", "Entry age 18 to 40 years.", "Annual turnover not more than Rs 1.5 crore."],
                          "hi": ["स्व-रोज़गार दुकानदार, रिटेल मालिक और दूसरे व्यापारी।", "उम्र 18 से 40 साल।", "सालाना टर्नओवर 1.5 करोड़ रुपये से ज़्यादा नहीं।"],
                          "mr": ["स्वयंरोजगार दुकानदार, किरकोळ विक्रेते व इतर व्यापारी.", "वय 18 ते 40 वर्षे.", "वार्षिक उलाढाल 1.5 कोटी रुपयांपेक्षा जास्त नसावी."]},
        "benefit": {"en": "Pension of Rs 3,000 per month, with a matching contribution by the Government of India.",
                    "hi": "हर महीने 3,000 रुपये पेंशन, सरकार बराबर का अंशदान देती है।",
                    "mr": "दर महिना 3,000 रुपये पेन्शन, सरकार तितकेच अंशदान देते."},
        "documents": {}, "how_to_apply": {"en": "Enrol via the maandhan.in portal or a Common Service Centre (CSC).",
                                          "hi": "maandhan.in पोर्टल या कॉमन सर्विस सेंटर (CSC) से नामांकन।",
                                          "mr": "maandhan.in पोर्टल किंवा कॉमन सर्व्हिस सेंटर (CSC) मधून नोंदणी."},
        "eligibility": {"min_age": 18, "max_age": 40, "max_turnover": 15000000},
    },
    {
        "id": "e-shram", "verified": 1,
        "name": t("e-Shram registration (for your workers)", "ई-श्रम रजिस्ट्रेशन (आपके मज़दूरों के लिए)", "ई-श्रम नोंदणी (तुमच्या कामगारांसाठी)"),
        "aliases": ["e-shram", "eshram", "ई-श्रम", "shram card", "labour card"],
        "ministry": "Ministry of Labour & Employment",
        "official_url": "https://eshram.gov.in/", "source_url": "https://eshram.gov.in/indexmain",
        "business_types": ["contractor", "kirana", "tailor", "dairy"], "states": [],
        "who_can_apply": {}, "benefit": {},
        "documents": {}, "how_to_apply": {"en": "Online at register.eshram.gov.in, the eShram mobile app, the UMANG app, or a Common Service Centre (CSC).",
                                          "hi": "register.eshram.gov.in पर ऑनलाइन, eShram मोबाइल ऐप, UMANG ऐप या कॉमन सर्विस सेंटर (CSC) से।",
                                          "mr": "register.eshram.gov.in वर ऑनलाइन, eShram मोबाइल ॲप, UMANG ॲप किंवा कॉमन सर्व्हिस सेंटर (CSC) मधून."},
        "eligibility": {},
    },
    # Could not be verified on an official page on 2026-12-08 (sites unreachable / blocked):
    # stored with verified = 0 and never shown until checked.
    *[{"id": sid, "verified": 0, "name": t(n, n, n), "aliases": al, "ministry": mi, "official_url": url, "source_url": url,
       "business_types": bt, "states": [], "who_can_apply": {}, "benefit": {}, "documents": {}, "how_to_apply": {},
       "eligibility": {}}
      for sid, n, al, mi, url, bt in (
          ("pmmy", "Pradhan Mantri Mudra Yojana", ["mudra", "मुद्रा"], "Ministry of Finance", "https://www.mudra.org.in/",
           ["kirana", "tailor", "contractor", "dairy"]),
          ("pmegp", "PMEGP", ["pmegp"], "Ministry of MSME (KVIC)", "https://www.kviconline.gov.in/pmegpeportal/",
           ["kirana", "tailor", "dairy"]),
          ("pmjjby", "PM Jeevan Jyoti Bima Yojana", ["pmjjby", "jeevan jyoti"], "Ministry of Finance",
           "https://jansuraksha.gov.in/", ["kirana", "tailor", "contractor", "dairy"]),
          ("pmsby", "PM Suraksha Bima Yojana", ["pmsby", "suraksha bima"], "Ministry of Finance", "https://jansuraksha.gov.in/",
           ["kirana", "tailor", "contractor", "dairy"]),
          ("kcc-ahd", "Kisan Credit Card (animal husbandry and dairy)", ["kcc", "kisan credit"], "Department of Animal Husbandry and Dairying",
           "https://dahd.gov.in/", ["dairy"]),
          ("bocw", "Building and Other Construction Workers welfare boards", ["bocw", "construction workers welfare"],
           "Ministry of Labour & Employment", "https://labour.gov.in/", ["contractor"]),
      )],
]
ALIASES = {s["id"]: s.get("aliases", []) for s in SEED}


async def seed(db) -> int:
    """Insert or refresh the seed records (idempotent; runs at startup)."""
    n = 0
    for s in SEED:
        row = await db.get(Scheme, s["id"])
        fields = dict(name=s["name"], ministry=s["ministry"], official_url=s["official_url"],
                      business_types=s["business_types"], states=s["states"], who_can_apply=s["who_can_apply"],
                      benefit=s["benefit"], documents=s["documents"], how_to_apply=s["how_to_apply"],
                      eligibility_json=s.get("eligibility") or {}, source_url=s["source_url"],
                      last_verified_at=VERIFIED_ON if s["verified"] else "", verified=s["verified"])
        if row is None:
            db.add(Scheme(id=s["id"], **fields))
            n += 1
        elif row.last_verified_at <= (fields["last_verified_at"] or ""):
            for k, v in fields.items():
                setattr(row, k, v)
    await db.commit()
    return n


def _l(d: dict | list | str | None, lang: str):
    if isinstance(d, dict):
        return d.get(lang) or d.get(base_lang(lang)) or d.get("en") or ([] if any(isinstance(v, list) for v in d.values()) else "")
    return d or ""


def fits(biz: Business, types: list | None) -> bool:
    """A scheme for these business types fits this business: by its type or an enabled module (K11)."""
    from app.services import catalog

    return catalog.matches_types(biz.persona, list((biz.profile_json or {}).get("modules") or []), types)


def scheme_json(s: Scheme, lang: str, status: str = "", biz: Business | None = None) -> dict:
    name = _l(s.name, lang)
    benefit = _l(s.benefit, lang)
    who = _l(s.who_can_apply, lang) or []
    docs = _l(s.documents, lang) or []
    how = _l(s.how_to_apply, lang)
    return {"id": s.id, "name": name, "ministry": s.ministry, "official_url": s.official_url,
            "source_url": s.source_url, "last_verified_at": s.last_verified_at, "business_types": s.business_types,
            "states": s.states or [], "all_india": not s.states, "benefit": benefit or word(SEE_SITE, lang),
            "benefit_known": bool(benefit), "who_can_apply": who, "documents": docs, "how_to_apply": how or word(SEE_SITE, lang),
            "status": status, "see_site": word(SEE_SITE, lang),
            "for_my_business": bool(biz and fits(biz, s.business_types)),
            "for_my_state": bool(biz and (not s.states or biz.state in s.states)),
            "new": False}


async def statuses(db, biz_id: str) -> dict[str, str]:
    rows = (await db.execute(select(BusinessSchemeStatus).where(BusinessSchemeStatus.business_id == biz_id))).scalars()
    return {r.scheme_id: r.status for r in rows}


async def listing(c: C, filt: str = "mine") -> dict:
    """Only verified schemes. filt: mine (business type) | state | new | all."""
    rows = (await c.db.execute(select(Scheme).where(Scheme.verified == 1))).scalars().all()
    st = await statuses(c.db, c.biz.id)
    out = []
    for s in rows:
        j = scheme_json(s, c.lang, st.get(s.id, ""), c.biz)
        j["new"] = s.id not in st
        if filt == "mine" and not j["for_my_business"]:
            continue
        if filt == "state" and not (j["for_my_state"] and j["for_my_business"]):
            continue
        if filt == "new" and not (j["new"] and j["for_my_business"]):
            continue
        out.append(j)
    out.sort(key=lambda j: (not j["for_my_business"], not j["new"], j["name"]))
    updates = (await c.db.execute(select(SchemeUpdate).order_by(SchemeUpdate.found_at.desc()).limit(20))).scalars().all()
    ups = [{"id": u.id, "title": u.title, "summary": _l(u.summary_json, c.lang), "source_url": u.source_url,
            "scheme_id": u.scheme_id, "found_at": u.found_at.isoformat() if u.found_at else ""}
           for u in updates if fits(c.biz, u.business_types)]
    return {"schemes": out, "updates": ups, "notice": word(NO_PRIVATE, c.lang), "final_word": word(FINAL_WORD, c.lang)}


async def set_status(c: C, scheme_id: str, status: str) -> None:
    row = (await c.db.execute(select(BusinessSchemeStatus).where(BusinessSchemeStatus.business_id == c.biz.id,
                                                                 BusinessSchemeStatus.scheme_id == scheme_id))).scalar_one_or_none()
    if row is None:
        c.db.add(BusinessSchemeStatus(business_id=c.biz.id, scheme_id=scheme_id, status=status))
    else:
        row.status = status
        row.updated_at = now_ist()
    await c.db.commit()


def find_in_text(text: str, schemes: list[Scheme]) -> Scheme | None:
    low = (text or "").lower()
    for s in schemes:
        for a in [*ALIASES.get(s.id, []), (s.name or {}).get("en", "").lower()]:
            if a and re.search(rf"(?<!\w){re.escape(a.lower())}(?!\w)", low):
                return s
    return None


def explain_text(s: Scheme, lang: str) -> str:
    """Grounded answer: only the stored record's fields."""
    j = scheme_json(s, lang)
    lab = {"hi": ("फ़ायदा", "कौन ले सकता है", "दस्तावेज़", "कैसे करें", "स्रोत"),
           "mr": ("फायदा", "कोण घेऊ शकतो", "कागदपत्रे", "कसे करावे", "स्रोत"),
           "en": ("Benefit", "Who can apply", "Documents", "How to apply", "Source")}[base_lang(lang)]
    parts = [f"{j['name']}.", f"{lab[0]}: {j['benefit']}"]
    if j["who_can_apply"]:
        parts.append(f"{lab[1]}: " + " ".join(j["who_can_apply"]))
    if j["documents"]:
        parts.append(f"{lab[2]}: " + "; ".join(j["documents"]))
    parts.append(f"{lab[3]}: {j['how_to_apply']}")
    parts.append(word(FINAL_WORD, lang))
    return " ".join(parts)


async def explain(c: C, scheme_id: str) -> dict:
    s = await c.db.get(Scheme, scheme_id)
    if s is None or not s.verified:
        return {"text": word(SEE_SITE, c.lang), "source_url": s.official_url if s else "", "grounded": True}
    base = explain_text(s, c.lang)
    text = base
    if settings.ai_enabled:
        try:
            simple = await gemini.text(
                "Explain this government scheme to a small shop owner in very simple words, in the same language "
                "and script as the RECORD. Use ONLY facts from the RECORD; do not add amounts, dates or conditions "
                "that are not in it. 4 short sentences. End with the record's last sentence unchanged.",
                f"RECORD: {base}", max_tokens=350)
            nums_ok = set(numbers_in(simple or "")) <= set(numbers_in(base))
            if simple and nums_ok:
                text = simple.strip()
        except gemini.GeminiError:
            pass
    await set_status(c, scheme_id, "seen")
    return {"text": text, "source_url": s.source_url, "official_url": s.official_url, "grounded": True,
            "scheme": scheme_json(s, c.lang, "seen", c.biz)}


def check_one(s: Scheme, a: dict) -> dict:
    """Rule check against what the owner told us. likely | unlikely | unknown, with reasons."""
    e = s.eligibility_json or {}
    reasons, unknown, bad = [], [], []
    age = a.get("age")
    if e.get("min_age") is not None:
        (unknown if age is None else bad if age < e["min_age"] else reasons).append(f"age ≥ {e['min_age']}")
    if e.get("max_age") is not None:
        (unknown if age is None else bad if age > e["max_age"] else reasons).append(f"age ≤ {e['max_age']}")
    if e.get("max_turnover") is not None:
        ys = a.get("yearly_sales")
        (unknown if ys is None else bad if ys > e["max_turnover"] else reasons).append(f"turnover ≤ {e['max_turnover']:,.0f}")
    if e.get("max_monthly_income") is not None:
        mi = a.get("monthly_income")
        (unknown if mi is None else bad if mi > e["max_monthly_income"] else reasons).append(f"income ≤ {e['max_monthly_income']:,.0f}/month")
    for req in e.get("requires") or []:
        v = a.get(req)
        (unknown if v is None else bad if not v else reasons).append(req)
    if a.get("business_type") and s.business_types and a["business_type"] not in s.business_types:
        bad.append("business type")
    if s.states and a.get("state") and a["state"] not in s.states:
        bad.append("state")
    verdict = "unlikely" if bad else "unknown" if unknown or not (e or reasons) else "likely"
    return {"verdict": verdict, "ok": reasons, "not_ok": bad, "unknown": unknown}


VERDICT = {"likely": {"hi": "शायद आप पात्र हैं", "mr": "कदाचित तुम्ही पात्र आहात", "en": "You may be eligible"},
           "unlikely": {"hi": "शायद आप पात्र नहीं हैं", "mr": "कदाचित तुम्ही पात्र नाही", "en": "You may not be eligible"},
           "unknown": {"hi": "पक्का नहीं कह सकते, ऑफिशियल साइट पर देखें", "mr": "नक्की सांगता येत नाही, अधिकृत साइटवर पहा",
                       "en": "Not sure; please check the official site"}}


async def eligibility(c: C, answers: dict, scheme_id: str = "") -> dict:
    """Prefilled from the profile and the books; the owner's answers win."""
    from app.services import finance

    a = {"business_type": c.biz.persona, "state": c.biz.state}
    if "yearly_sales" not in answers:
        s = await finance.summary(c, "month")
        if s["sales"]:
            a["yearly_sales"] = round(s["sales"] * 12, 0)  # rough, from this month's books
    a.update({k: v for k, v in (answers or {}).items() if v is not None})
    q = select(Scheme).where(Scheme.verified == 1)
    rows = [s for s in (await c.db.execute(q)).scalars().all()
            if (scheme_id and s.id == scheme_id) or (not scheme_id and fits(c.biz, s.business_types))]
    out = []
    for s in rows:
        r = check_one(s, a)
        j = scheme_json(s, c.lang, "", c.biz)
        out.append({"scheme": j, **r, "verdict_text": word(VERDICT[r["verdict"]], c.lang),
                    "documents": j["documents"], "say": f"{j['name']}: {word(VERDICT[r['verdict']], c.lang)}. "
                                                        + (("; ".join(j["documents"]) + ". ") if r["verdict"] == "likely" and j["documents"] else "")
                                                        + word(FINAL_WORD, c.lang)})
    order = {"likely": 0, "unknown": 1, "unlikely": 2}
    out.sort(key=lambda x: order[x["verdict"]])
    return {"answers_used": a, "results": out, "final_word": word(FINAL_WORD, c.lang), "notice": word(NO_PRIVATE, c.lang)}


# ── daily update job ──────────────────────────────────────────────────────────────────────
KEYWORDS = {
    "kirana": ["msme", "micro enterprise", "trader", "vyapari", "shop", "retail", "street vendor", "mudra", "svanidhi", "udyam"],
    "tailor": ["artisan", "vishwakarma", "tailor", "darzi", "textile", "msme", "mudra", "udyam"],
    "contractor": ["construction worker", "bocw", "e-shram", "eshram", "labour", "msme", "udyam", "mudra"],
    "dairy": ["dairy", "milk", "animal husbandry", "livestock", "kisan credit", "cattle", "pashu", "nlm", "ahidf"],
}
_ITEM = re.compile(r"<item>(.*?)</item>", re.S | re.I)
_TAG = lambda tag: re.compile(rf"<{tag}[^>]*>(.*?)</{tag}>", re.S | re.I)  # noqa: E731


def parse_feed(text: str) -> list[dict]:
    """RSS items (title, link, description); a plain page becomes one item."""
    items = []
    for m in _ITEM.finditer(text or ""):
        body = m.group(1)
        get = lambda t: re.sub(r"<!\[CDATA\[|\]\]>|<[^>]+>", " ", (_TAG(t).search(body) or [None, ""])[1] or "").strip()  # noqa: E731
        items.append({"title": " ".join(get("title").split())[:300], "link": get("link")[:300],
                      "text": " ".join(get("description").split())[:3000]})
    return items


def match_types(text: str) -> list[str]:
    low = (text or "").lower()
    return [bt for bt, words in KEYWORDS.items() if any(w in low for w in words)]


async def daily_job(db, test_items: list[dict] | None = None) -> dict:
    """Fetch the configured official sources (rate limited, public pages only), store new or
    changed scheme items for the 4 business types, summarise ONLY from the fetched text, and
    notify matching businesses in their language."""
    from app.services import finance

    items: list[dict] = []
    if test_items is not None:
        items = test_items
    else:
        for i, url in enumerate(u.strip() for u in settings.scheme_sources.split(",") if u.strip()):
            if not url.startswith("https://"):
                continue
            if i:
                time.sleep(2)  # be polite: one request every 2 s
            try:
                async with httpx.AsyncClient(timeout=20, follow_redirects=True,
                                             headers={"User-Agent": "SpeakBook-schemes-check/1.0"}) as client:
                    r = await client.get(url)
                if r.status_code != 200:
                    continue
                got = parse_feed(r.text) or [{"title": url, "link": url, "text": re.sub(r"<[^>]+>", " ", r.text)[:3000]}]
                for g in got:
                    g.setdefault("source", url)
                items.extend(got)
            except httpx.HTTPError:
                log.warning("scheme source unreachable")
    added, notified = 0, 0
    for it in items:
        content = f"{it.get('title', '')}\n{it.get('text', '')}"
        types = match_types(content)
        if not types:
            continue
        h = hashlib.sha256(content.encode("utf-8")).hexdigest()
        if (await db.execute(select(SchemeUpdate).where(SchemeUpdate.content_hash == h))).scalar_one_or_none():
            continue
        summary = {"en": it.get("title", "")[:300]}
        if settings.ai_enabled and it.get("text"):
            for lang in ("hi", "mr", "en"):
                try:
                    s = await gemini.text("Summarise for a small business owner in 2 short sentences, in the language "
                                          f"'{lang}'. Use ONLY facts in the TEXT; no amounts or dates that are not in it.",
                                          f"TEXT: {content[:3000]}", max_tokens=200)
                    if s and set(numbers_in(s)) <= set(numbers_in(content)):
                        summary[lang] = s.strip()
                except gemini.GeminiError:
                    break
        known = (await db.execute(select(Scheme))).scalars().all()
        sch = find_in_text(content, known)
        upd = SchemeUpdate(scheme_id=sch.id if sch else None, title=it.get("title", "")[:300], summary_json=summary,
                           business_types=types, source_url=(it.get("link") or it.get("source") or "")[:300],
                           content_hash=h)
        db.add(upd)
        await db.flush()
        added += 1
        for biz in (await db.execute(select(Business))).scalars():
            if biz.persona not in types:
                continue
            lang = (biz.languages or ["hi"])[0]
            title = word({"hi": "आपके बिज़नेस के लिए नई योजना", "mr": "तुमच्या व्यवसायासाठी नवी योजना",
                          "en": "A new scheme for your business"}, lang)
            await finance.notify(db, biz.id, "scheme", title, _l(summary, lang) or upd.title,
                                 link=f"/schemes?update={upd.id}", data={"update_id": upd.id, "source_url": upd.source_url})
            notified += 1
    await db.commit()
    return {"items": len(items), "added": added, "notified": notified}


