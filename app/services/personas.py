"""Business profiles. One profile JSON drives the whole app: registers (kind, fields, units,
validation ranges, trigger words), skills, home cards, quick questions and example phrases.
A new business type is a new entry here (or a Gemini-built custom profile), not new code.

Sign convention for `delta` (a person's running balance): delta > 0 means the person owes the
business more; delta < 0 means the business owes them more (or they paid).
"""

import copy
import re

# ── Shared vocabulary ─────────────────────────────────────────────────────────────────────
MONEY_IN_WORDS = [  # money received FROM a person ("Ramesh ne 100 diye")
    "diye", "diya", "di", "de gaya", "de gayi", "mile", "mila", "mili", "aaye", "aaya", "aayi",
    "jama", "paid", "received", "gave", "chukaya", "bhara", "lauta", "lautaye",
    "दिए", "दिया", "दी", "मिले", "मिला", "आए", "आये", "जमा", "दिले", "दिली", "मिळाले", "भरले", "चुकाया",
]
MONEY_OUT_WORDS = [  # money paid TO a person ("Suresh ko 500 diye")
    "ko diye", "ko diya", "ko di", "ko bheje", "ko paid", "ko advance", "ला दिले", "को दिए", "को दिया",
    "advance diya", "advance diye", "paid to", "bheje",
]
CREDIT_WORDS = [  # person takes goods on credit ("Ramesh 250 udhaar")
    "udhaar", "udhar", "udhari", "udhaari", "credit", "khata", "khate", "le gaya", "le gayi", "liya",
    "liye", "उधार", "उधारी", "उधारीत", "खाते", "ले गया", "लिया", "नेले",
    # D44: the everyday credit word in other Indian languages (no-AI path; UL phase 4 starts here)
    "கடன்", "అప్పు", "ಸಾಲ", "കടം", "ধার", "ধারে", "ধাৰ", "ઉધાર", "ਉਧਾਰ", "ଉଧାର", "ادھار",
]
PERIOD_WORDS = {
    "today": ["aaj", "today", "aj", "आज", "abhi tak"],
    "yesterday": ["kal", "yesterday", "कल", "काल"],
    "week": ["hafte", "hafta", "week", "saptah", "हफ्ते", "हफ्ता", "सप्ताह", "आठवड्यात", "आठवडा", "aathavda"],
    "month": ["mahine", "mahina", "month", "maheene", "महीने", "महीना", "महिन्यात", "महिना", "mahinyat"],
}


def t(en: str, hi: str, mr: str = "") -> dict:
    return {"en": en, "hi": hi, "mr": mr or hi}


def _money_field(lo: float = 1, hi: float = 10_000_000) -> dict:
    return {"key": "amount", "type": "money", "label": t("Amount", "रकम", "रक्कम"), "min": lo, "max": hi}


# ── Register templates ────────────────────────────────────────────────────────────────────
def udhaar_register(key: str = "udhaar", title: dict | None = None, noun: dict | None = None) -> dict:
    return {
        "key": key, "kind": "ledger", "icon": "account_balance_wallet",
        "title": title or t("Udhaar", "उधार", "उधारी"),
        "words": CREDIT_WORDS + ["baaki", "baki", "बाकी", "बाक़ी"],
        "fields": [_money_field(1, 1_000_000)],
        "person_required": True,
        "person_noun": noun or t("customer", "ग्राहक", "ग्राहक"),
        "big_figure": "balance_total",
    }


def money_register(key: str, title: dict, words: list[str], icon: str, hi_limit: float = 10_000_000,
                   big: str = "today_total") -> dict:
    return {
        "key": key, "kind": "money", "icon": icon, "title": title, "words": words,
        "fields": [_money_field(1, hi_limit), {"key": "note", "type": "text", "label": t("Note", "नोट", "टीप")}],
        "person_required": False, "big_figure": big,
    }


def stock_register(key: str, title: dict, words: list[str], items: list[str], icon: str = "inventory_2") -> dict:
    return {
        "key": key, "kind": "quantity", "icon": icon, "title": title, "words": words,
        "fields": [
            {"key": "item", "type": "text", "label": t("Item", "सामान", "माल")},
            {"key": "qty", "type": "number", "label": t("Quantity", "मात्रा", "संख्या"), "min": 0, "max": 100000},
            {"key": "unit", "type": "text", "label": t("Unit", "इकाई", "एकक")},
            {"key": "rate", "type": "money", "label": t("Rate", "रेट", "दर"), "min": 0, "max": 1_000_000},
        ],
        "items": items,
        "in_words": ["aaya", "aaye", "aayi", "mangaya", "kharida", "liya", "aaya hai", "received", "in", "आया",
                     "आए", "आले", "आला", "मंगाया", "खरीदा", "घेतले"],
        "out_words": ["gaya", "gaye", "laga", "lage", "use", "kharch", "bika", "biki", "nikla", "khatam",
                      "गया", "लगा", "लगे", "बिका", "खत्म", "वापरले", "संपले", "गेले",
                      # sold (2026-12-11: "2 kilo atta becha" was +2 kg)
                      "becha", "beche", "bechi", "bech diya", "bech diye", "sold", "बेचा", "बेचे", "बेची", "बेच दिया",
                      "विकले", "विकली", "विकला"],
        "set_words": ["bacha", "bachi", "bache", "baki hai", "remaining", "left", "बचा", "बची", "बचे", "शिल्लक"],
        "low_stock": 5,
        "person_required": False, "big_figure": "stock_items",
    }


def attendance_register(key: str, title: dict, noun: dict, words: list[str], wage: float = 0,
                        icon: str = "groups", salary: float = 0) -> dict:
    return {
        "key": key, "kind": "attendance", "icon": icon, "title": title, "words": words,
        "fields": [
            {"key": "status", "type": "enum", "options": ["present", "absent", "half"],
             "label": t("Status", "हाज़िरी", "हजेरी")},
            {"key": "count", "type": "number", "label": t("Count", "गिनती", "संख्या"), "min": 0, "max": 500},
        ],
        "present_words": ["aaye", "aaya", "aayi", "aaya tha", "present", "hazir", "kaam pe", "kaam par",
                          "kaam kiya", "kaam kiye", "came", "worked", "आए", "आया", "आई", "आले", "आला", "आली", "हाजिर",
                          "हजर", "काम किया", "काम केले"],
        "absent_words": ["nahi aaye", "nahi aaya", "nahi aayi", "absent", "chutti", "nahin aayi", "nahin aaya",
                         "नहीं आए", "नहीं आया", "नहीं आई", "आली नाही", "आला नाही", "आले नाहीत", "सुट्टी", "छुट्टी",
                         "gairhazir", "गैरहाजिर"],
        "half_words": ["aadha din", "half day", "aadhe din", "आधा दिन", "आधे दिन", "अर्धा दिवस", "half"],
        "person_noun": noun,
        "person_required": False, "big_figure": "today_count",
        "default_settings": {"wage": wage, "wage_type": "day" if wage else "", "hours_per_day": 8,
                             "salary": salary},
    }


MEASURE_FIELDS = [
    {"key": "chest", "label": t("Chest", "छाती", "छाती"), "min": 20, "max": 70,
     "words": ["chhati", "chati", "chhaati", "chest", "seena", "छाती", "सीना", "bust", "चेस्ट", "बस्ट"]},
    {"key": "waist", "label": t("Waist", "कमर", "कंबर"), "min": 18, "max": 70,
     "words": ["kamar", "kambar", "waist", "कमर", "कंबर", "वेस्ट"]},
    {"key": "hip", "label": t("Hip", "हिप", "हिप"), "min": 20, "max": 80,
     "words": ["hip", "hips", "seat", "kulha", "हिप", "हिप्स", "सीट", "कूल्हा"]},
    {"key": "shoulder", "label": t("Shoulder", "कंधा", "खांदा"), "min": 10, "max": 30,
     "words": ["kandha", "khanda", "shoulder", "कंधा", "खांदा", "tira", "शोल्डर", "तीरा"]},
    {"key": "sleeve", "label": t("Sleeve", "बाँह", "बाही"), "min": 4, "max": 36,
     "words": ["baah", "bah", "baanh", "bahi", "baahi", "sleeve", "aasteen", "बाँह", "बांह", "बाही", "आस्तीन", "स्लीव"]},
    {"key": "length", "label": t("Length", "लंबाई", "लांबी"), "min": 10, "max": 70,
     "words": ["lambai", "lamba", "lambi", "length", "लंबाई", "लांबी", "उंची", "लेंथ"]},
    {"key": "neck", "label": t("Neck", "गला", "गळा"), "min": 4, "max": 25,
     "words": ["gala", "neck", "गला", "गळा", "नेक"]},
    {"key": "armhole", "label": t("Armhole", "आर्महोल", "आर्महोल"), "min": 10, "max": 30,
     "words": ["armhole", "mohri", "मोहरी"]},
]


def measure_register() -> dict:
    return {
        "key": "measurements", "kind": "measure", "icon": "straighten",
        "title": t("Measurements", "नाप", "माप"),
        "words": ["naap", "nap", "maap", "measurement", "नाप", "माप"],
        "fields": [dict(f, type="number", unit="in") for f in MEASURE_FIELDS],
        "person_required": True, "person_noun": t("customer", "ग्राहक", "ग्राहक"),
        "big_figure": "people_count",
    }


def order_register() -> dict:
    return {
        "key": "orders", "kind": "order", "icon": "receipt_long",
        "title": t("Orders", "ऑर्डर", "ऑर्डर"),
        "words": ["order", "ऑर्डर", "silai", "सिलाई", "stitch", "banana hai", "delivery", "डिलीवरी"],
        "fields": [
            {"key": "item", "type": "text", "label": t("Item", "कपड़ा", "कपडा")},
            {"key": "qty", "type": "number", "label": t("Qty", "संख्या", "संख्या"), "min": 1, "max": 200},
            {"key": "price", "type": "money", "label": t("Price", "दाम", "किंमत"), "min": 0, "max": 200000},
            {"key": "due", "type": "date", "label": t("Delivery", "डिलीवरी", "डिलिव्हरी")},
            {"key": "status", "type": "enum", "options": ["pending", "ready", "delivered"],
             "label": t("Status", "स्थिति", "स्थिती")},
        ],
        "items": ["blouse", "kurti", "kurta", "salwar", "suit", "lehenga", "fall", "pico", "pant", "shirt",
                  "dress", "frock", "saree", "ब्लाउज़", "ब्लाउज", "कुर्ती", "सलवार", "सूट", "फॉल"],
        "person_required": True, "person_noun": t("customer", "ग्राहक", "ग्राहक"),
        "big_figure": "pending_orders",
    }


def collection_register() -> dict:
    return {
        "key": "milk", "kind": "collection", "icon": "water_drop",
        "title": t("Milk collection", "दूध संकलन", "दूध संकलन"),
        "words": ["doodh", "dudh", "milk", "litre", "liter", "fat", "दूध", "लीटर", "लिटर", "फॅट", "फैट"],
        "fields": [
            {"key": "shift", "type": "enum", "options": ["morning", "evening"], "label": t("Shift", "पाली", "वेळ")},
            {"key": "litres", "type": "number", "label": t("Litres", "लीटर", "लिटर"), "min": 0.1, "max": 200},
            {"key": "fat", "type": "number", "label": t("Fat", "फैट", "फॅट"), "min": 2, "max": 12},
            {"key": "rate", "type": "money", "label": t("Rate", "रेट", "दर"), "min": 0, "max": 500},
        ],
        "morning_words": ["subah", "savere", "sakal", "morning", "सुबह", "सकाळ", "सकाळी"],
        "evening_words": ["shaam", "sham", "evening", "sandhya", "शाम", "संध्याकाळ", "संध्याकाळी"],
        "person_required": True, "person_noun": t("farmer", "किसान", "शेतकरी"),
        "big_figure": "today_litres",
        "default_settings": {"rate": 40},
    }


def household_milk_register() -> dict:
    reg = stock_register("milk", t("Milk", "दूध", "दूध"), ["doodh", "dudh", "milk", "दूध"], ["doodh"],
                         icon="water_drop")
    reg["kind"] = "quantity"
    reg["daily"] = True
    reg["big_figure"] = "month_qty"
    for f in reg["fields"]:
        if f["key"] == "qty":
            f["max"] = 20  # a household never takes 900 litres a day (PRD edge case)
    reg["default_settings"] = {"rate": 60, "unit": "L"}
    return reg


# ── Skills library ────────────────────────────────────────────────────────────────────────
def skill(key: str, name: dict, icon: str, desc: dict, output: str, handler: str = "", prompt: str = "",
          inputs: list[str] | None = None, triggers: list[str] | None = None) -> dict:
    return {
        "key": key, "name": name, "icon": icon, "description": desc,
        "triggers": triggers or [],
        "recipe": {"handler": handler, "prompt": prompt, "output": output,
                   "inputs": inputs or ["text_box", "selected_text", "clipboard", "chat_name"]},
    }


# Speaky: the AI counter assistant. A system skill: pinned to bubble slot 1 for every persona
# and every user; it can't be unpinned or deleted (api/skills.py).
SPEAKY_KEY = "speaky"
SPEAKY_SKILL = {
    "key": SPEAKY_KEY, "name": t("Speaky", "Speaky", "Speaky"), "icon": "storefront",
    "description": t("Serve a customer in their language", "ग्राहक की भाषा में ग्राहक को संभाले",
                     "ग्राहकाच्या भाषेत ग्राहकाला सांभाळा"),
    "triggers": ["speaky", "dubhashiya", "grahak ki bhasha"],
    "recipe": {"handler": "open_speaky", "prompt": "", "output": "open", "inputs": [], "route": "/speaky"},
}

SKILLS: dict[str, dict] = {s["key"]: s for s in [
    skill("explain", t("Explain", "समझाओ", "समजावा"), "translate",
          t("Explain a message in your language", "मैसेज अपनी भाषा में समझें", "मेसेज आपल्या भाषेत समजा"),
          "speak", handler="explain_text", triggers=["samjhao", "isko samjhao", "explain", "समझाओ", "समजाव"]),
    skill("pro_reply", t("Pro reply", "अच्छा जवाब", "छान उत्तर"), "edit_note",
          t("Turn what you say into a polished reply", "बोलकर बढ़िया जवाब लिखें", "बोलून व्यवस्थित उत्तर लिहा"),
          "type", handler="write_reply", triggers=["reply", "jawab", "जवाब", "उत्तर"]),
    skill("pay_reminder", t("Remind", "याद दिलाओ", "आठवण"), "notifications_active",
          t("Payment reminder with the pending amount", "बाकी रकम का रिमाइंडर", "बाकी रकमेची आठवण"),
          "type", handler="payment_reminder", triggers=["reminder", "yaad dilao", "याद दिलाओ"]),
    skill("make_bill", t("Bill", "बिल", "बिल"), "receipt",
          t("Make a bill PDF for this person", "इस व्यक्ति का बिल PDF", "या व्यक्तीचे बिल PDF"),
          "pdf", handler="make_bill", triggers=["bill bhejo", "bill banao", "बिल"]),
    skill("today_summary", t("Today", "आज का हिसाब", "आजचा हिशोब"), "today",
          t("Today's totals in one line", "आज का पूरा हिसाब", "आजचा संपूर्ण हिशोब"),
          "speak", handler="today_summary", triggers=["aaj ka hisaab", "today summary", "आज का हिसाब"]),
    skill("to_english", t("English", "अंग्रेज़ी", "इंग्रजी"), "g_translate",
          t("Translate to English", "अंग्रेज़ी में बदलें", "इंग्रजीत भाषांतर"),
          "type", handler="translate_en", triggers=["english mein", "translate"]),
    skill("to_mine", t("My language", "मेरी भाषा", "माझी भाषा"), "language",
          t("Translate to my language", "मेरी भाषा में बदलें", "माझ्या भाषेत"),
          "speak", handler="translate_mine", triggers=["meri bhasha", "hindi mein"]),
    skill("customer_hisaab", t("Hisaab", "ग्राहक हिसाब", "ग्राहक हिशोब"), "person_search",
          t("This customer's balance and last entries", "ग्राहक का बाकी और पिछली एंट्री", "ग्राहकाची बाकी व नोंदी"),
          "speak", handler="customer_hisaab"),
    skill("supplier_order", t("Supplier order", "सप्लायर ऑर्डर", "सप्लायर ऑर्डर"), "local_shipping",
          t("Draft an order for low stock items", "कम स्टॉक का ऑर्डर लिखें", "कमी मालाची ऑर्डर"),
          "type", handler="supplier_order"),
    skill("labour_bill", t("Labour bill", "मजदूरी बिल", "मजुरी बिल"), "engineering",
          t("This week's labour bill PDF", "इस हफ्ते का मजदूरी बिल", "या आठवड्याचे मजुरी बिल"),
          "pdf", handler="labour_bill"),
    skill("material_order", t("Material order", "माल ऑर्डर", "माल ऑर्डर"), "construction",
          t("Draft a material order message", "माल मंगाने का मैसेज", "माल मागवण्याचा मेसेज"),
          "type", handler="supplier_order"),
    skill("site_summary", t("Site summary", "साइट सारांश", "साइट सारांश"), "summarize",
          t("Labour, material and expenses today", "आज मजदूर, माल और खर्चा", "आज मजूर, माल आणि खर्च"),
          "speak", handler="today_summary"),
    skill("order_slip", t("Order slip", "ऑर्डर पर्ची", "ऑर्डर पावती"), "receipt_long",
          t("Order slip PDF with amount due", "बाकी रकम के साथ ऑर्डर पर्ची", "बाकी रकमेसह पावती"),
          "pdf", handler="make_bill"),
    skill("delivery_reminder", t("Delivery", "डिलीवरी याद", "डिलिव्हरी"), "event",
          t("Remind the customer of the delivery date", "डिलीवरी तारीख याद दिलाएँ", "डिलिव्हरी तारीख आठवण"),
          "type", handler="delivery_reminder"),
    skill("ready_pickup", t("Ready", "तैयार है", "तयार आहे"), "check_circle",
          t("Tell the customer the order is ready", "ऑर्डर तैयार है — बताएं", "ऑर्डर तयार आहे — कळवा"),
          "type", handler="ready_pickup"),
    skill("farmer_statement", t("Statement", "किसान हिसाब", "शेतकरी हिशोब"), "description",
          t("Farmer's statement PDF for the month", "किसान का महीने का हिसाब PDF", "शेतकऱ्याचा मासिक हिशोब"),
          "pdf", handler="statement"),
    skill("payment_due", t("Due list", "बाकी लिस्ट", "बाकी यादी"), "list_alt",
          t("Who is due for payment", "किसका भुगतान बाकी", "कोणाचे पैसे बाकी"),
          "speak", handler="payment_due_list"),
    skill("rate_update", t("Rate msg", "रेट मैसेज", "दर मेसेज"), "campaign",
          t("Message about the new milk rate", "नया रेट बताने का मैसेज", "नवीन दराचा मेसेज"),
          "type", handler="rate_update"),
    skill("milkman_bill", t("Milk bill", "दूध बिल", "दूध बिल"), "water_drop",
          t("This month's milk bill", "इस महीने का दूध बिल", "या महिन्याचे दूध बिल"),
          "speak", handler="milkman_bill"),
    skill("maid_salary", t("Maid salary", "बाई का वेतन", "बाईचा पगार"), "cleaning_services",
          t("Salary after leaves this month", "छुट्टियाँ काटकर वेतन", "सुट्ट्या वजा करून पगार"),
          "speak", handler="maid_salary"),
    skill("monthly_summary", t("Month", "महीने का हिसाब", "महिन्याचा हिशोब"), "calendar_month",
          t("This month's totals", "इस महीने का कुल", "या महिन्याचे एकूण"),
          "speak", handler="month_summary"),
    skill("reminder", t("Reminder", "रिमाइंडर", "आठवण"), "alarm",
          t("Write a polite reminder", "विनम्र रिमाइंडर लिखें", "नम्र आठवण लिहा"),
          "type", handler="write_reply", prompt="Write a short polite reminder message about: {input}"),
    skill("summary", t("Summary", "सारांश", "सारांश"), "summarize",
          t("Summarize the selected text", "चुने हुए टेक्स्ट का सारांश", "निवडलेल्या मजकुराचा सारांश"),
          "speak", handler="explain_text"),
    skill("thank_you", t("Thank you", "धन्यवाद", "धन्यवाद"), "favorite",
          t("Thank the customer", "ग्राहक को धन्यवाद", "ग्राहकाला धन्यवाद"),
          "type", handler="template",
          prompt="{greeting} {name} ji, aapka bahut bahut dhanyavaad 🙏"),
]}

COMMON_SKILLS = ["explain", "pro_reply", "pay_reminder", "make_bill", "today_summary", "to_english", "to_mine"]


# ── Personas ──────────────────────────────────────────────────────────────────────────────
def _q(en: str, hi: str, mr: str, query: str) -> dict:
    return {"label": t(en, hi, mr), "query": query}


PERSONAS: dict[str, dict] = {
    "kirana": {
        "title": t("Kirana / shop", "किराना दुकान", "किराणा दुकान"), "icon": "storefront",
        "keywords": ["kirana", "kiraana", "dukaan", "dukan", "shop", "store", "general store", "provision",
                     "grocery", "किराना", "किराणा", "दुकान", "स्टोर", "medical", "kapda", "hardware"],
        "registers": [
            udhaar_register(),
            stock_register("stock", t("Stock", "स्टॉक", "माल"), ["stock", "maal", "स्टॉक", "माल"],
                           ["aata", "atta", "chawal", "rice", "dal", "daal", "tel", "oil", "cheeni", "sugar", "namak",
                            "chai", "sabun", "biscuit", "doodh", "ghee", "आटा", "चावल", "दाल", "तेल", "चीनी", "साखर",
                            "पीठ", "तांदूळ", "डाळ", "मीठ"]),
            money_register("sales", t("Sales", "बिक्री", "विक्री"),
                           ["bikri", "bikree", "sale", "sales", "becha", "galla", "बिक्री", "विक्री", "गल्ला", "dhanda"],
                           "point_of_sale"),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"),
                           ["kharcha", "kharch", "expense", "kharche", "खर्चा", "खर्च", "bill bhara", "bijli", "rent",
                            "kiraya", "किराया", "भाडे"], "payments"),
        ],
        "skills": ["pay_reminder", "customer_hisaab", "supplier_order", "pro_reply", "explain", "make_bill",
                   "today_summary", "to_english", "to_mine", "thank_you"],
        "pinned": ["pay_reminder", "customer_hisaab", "supplier_order", "pro_reply", "explain"],
        "quick_questions": [
            _q("Today's account", "आज का हिसाब", "आजचा हिशोब", "aaj ka hisaab"),
            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai"),
            _q("Today's sales", "आज की बिक्री", "आजची विक्री", "aaj ki bikri kitni"),
            _q("Low stock", "कम स्टॉक", "कमी माल", "kya khatam hone wala hai"),
        ],
        "examples": {"hi": ["रमेश 250 उधार", "रमेश ने 100 दिए", "आज की बिक्री 4500"],
                     "mr": ["रमेश 250 उधारी", "रमेशने 100 दिले", "आजची विक्री 4500"],
                     "en": ["Ramesh 250 udhaar", "Ramesh paid 100", "Today's sales 4500"]},
    },
    "contractor": {
        "title": t("Construction contractor", "ठेकेदार", "कंत्राटदार"), "icon": "construction",
        "keywords": ["contractor", "construction", "thekedar", "theka", "site", "builder", "civil", "mistri",
                     "ठेकेदार", "कंत्राटदार", "बांधकाम", "साइट", "constructions"],
        "registers": [
            attendance_register("labour", t("Labour attendance", "मजदूर हाज़िरी", "मजूर हजेरी"),
                                t("worker", "मजदूर", "मजूर"),
                                ["mazdoor", "majdoor", "labour", "labor", "worker", "workers", "labours", "karigar", "mistri",
                                 "kamgar", "kaamgar", "मजदूर", "मज़दूर", "मजूर", "कारीगर", "कामगार", "हाज़िरी", "हजेरी",
                                 "attendance"], wage=0,
                                icon="engineering"),
            stock_register("material", t("Material", "माल", "साहित्य"),
                           ["material", "maal", "सामान", "माल", "साहित्य"],
                           ["cement", "sement", "reti", "ret", "sand", "gitti", "khadi", "sariya", "saria", "steel",
                            "eent", "int", "bricks", "tiles", "pipe", "सीमेंट", "रेत", "वाळू", "गिट्टी", "सरिया",
                            "ईंट", "विटा", "खडी", "टाइल्स"], icon="construction"),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"),
                           ["kharcha", "kharch", "expense", "diesel", "chai pani", "bhada", "खर्चा", "खर्च", "भाडा"],
                           "payments"),
            udhaar_register("client_payments", t("Client payments", "क्लाइंट भुगतान", "क्लायंट पेमेंट"),
                            t("client", "क्लाइंट", "क्लायंट")),
        ],
        "skills": ["labour_bill", "material_order", "site_summary", "pro_reply", "explain", "pay_reminder",
                   "make_bill", "today_summary", "to_english", "to_mine"],
        "pinned": ["labour_bill", "material_order", "site_summary", "pro_reply", "explain"],
        "quick_questions": [
            _q("Labour this week", "इस हफ्ते मजदूर", "या आठवड्यात मजूर", "is hafte kitne mazdoor aaye"),
            _q("Material left", "कितना माल बचा", "किती माल शिल्लक", "kitna maal bacha hai"),
            _q("Today's expenses", "आज का खर्चा", "आजचा खर्च", "aaj ka kharcha kitna"),
            _q("Client dues", "क्लाइंट बाकी", "क्लायंट बाकी", "kiska baaki hai"),
        ],
        "examples": {"hi": ["आज 12 मजदूर आए", "सीमेंट 40 बोरी", "डीजल 1500 खर्चा"],
                     "mr": ["आज 12 मजूर आले", "सिमेंट 40 गोणी", "डिझेल 1500 खर्च"],
                     "en": ["12 workers came today", "cement 40 bags", "diesel 1500 expense"]},
    },
    "tailor": {
        "title": t("Tailor / boutique", "दर्ज़ी / बुटीक", "शिंपी / बुटीक"), "icon": "content_cut",
        "keywords": ["tailor", "darzi", "darji", "boutique", "silai", "stitching", "blouse", "दर्जी", "दर्ज़ी",
                     "शिंपी", "बुटीक", "सिलाई", "शिलाई", "ladies tailor"],
        "registers": [
            measure_register(),
            order_register(),
            udhaar_register("payments", t("Payments", "भुगतान", "पेमेंट")),
            stock_register("materials", t("Materials", "सामग्री", "साहित्य"),
                           ["material", "materials", "kapda", "fabric", "lining", "सामग्री", "कपड़ा", "कापड"],
                           ["kapda", "fabric", "lining", "button", "dhaga", "thread", "zip", "lace", "कपड़ा", "धागा",
                            "बटन", "अस्तर"], icon="inventory_2"),
        ],
        "skills": ["order_slip", "delivery_reminder", "ready_pickup", "pay_reminder", "explain", "pro_reply",
                   "today_summary", "to_english", "to_mine", "thank_you"],
        "pinned": ["order_slip", "delivery_reminder", "ready_pickup", "pay_reminder", "explain"],
        "quick_questions": [
            _q("Today's deliveries", "आज की डिलीवरी", "आजची डिलिव्हरी", "aaj ki delivery kaun si hai"),
            _q("Pending orders", "बाकी ऑर्डर", "बाकी ऑर्डर", "kitne order baaki hai"),
            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai"),
        ],
        "examples": {"hi": ["मीना, छाती 34, कमर 28, बाँह साढ़े 14", "मीना 2 ब्लाउज़ 500, 15 तारीख", "मीना ने 300 दिए"],
                     "mr": ["मीना, छाती 34, कंबर 28, बाही साडे 14", "मीना 2 ब्लाउज 500", "मीनाने 300 दिले"],
                     "en": ["Meena chest 34 waist 28 sleeve 14.5", "Meena 2 blouse 500", "Meena paid 300"]},
    },
    "dairy": {
        "title": t("Dairy / milk centre", "डेयरी / दूध केंद्र", "डेअरी / दूध केंद्र"), "icon": "water_drop",
        "keywords": ["dairy", "doodh", "dudh", "milk", "dugdh", "sankalan", "डेयरी", "डेअरी", "दूध", "संकलन",
                     "milk centre", "milk center", "gwala", "गवळी"],
        "registers": [
            collection_register(),
            udhaar_register("farmer_payments", t("Payments to farmers", "किसान भुगतान", "शेतकरी पेमेंट"),
                            t("farmer", "किसान", "शेतकरी")),
            {"key": "rates", "kind": "rate", "icon": "sell", "title": t("Rates", "रेट", "दर"),
             "words": ["rate", "bhav", "dar", "रेट", "भाव", "दर"],
             "fields": [{"key": "rate", "type": "money", "label": t("Rate / litre", "रेट / लीटर", "दर / लिटर"),
                         "min": 10, "max": 500}],
             "person_required": False, "big_figure": "current_rate"},
            money_register("milk_sales", t("Milk sales", "दूध बिक्री", "दूध विक्री"),
                           ["doodh becha", "dudh becha", "milk sale", "milk sold", "दूध बेचा", "दूध बिक्री", "दूध विक्री",
                            "dairy ko diya", "sangh"], "local_drink"),
            stock_register("feed", t("Cattle feed", "पशु आहार", "पशुखाद्य"),
                           ["feed", "pashu aahar", "dana", "khal", "पशु आहार", "दाना", "खल", "पशुखाद्य", "पेंड"],
                           ["pashu aahar", "feed", "dana", "khal", "bhusa", "mineral", "पशु आहार", "दाना", "खल", "भूसा"],
                           icon="grass"),
        ],
        "skills": ["farmer_statement", "payment_due", "rate_update", "pro_reply", "explain", "today_summary",
                   "to_english", "to_mine", "make_bill"],
        "pinned": ["farmer_statement", "payment_due", "rate_update", "pro_reply", "explain"],
        "quick_questions": [
            _q("Milk today", "आज का दूध", "आजचे दूध", "aaj kitna doodh aaya"),
            _q("Payments due", "किसे देना है", "कोणाला द्यायचे", "kisko dena hai"),
            _q("This month", "इस महीने", "या महिन्यात", "is mahine kitna doodh"),
        ],
        "examples": {"hi": ["शंकर सुबह 6 लीटर, फैट 4.2", "गणेश शाम 4 लीटर", "शंकर को 2000 दिए"],
                     "mr": ["शंकर सकाळी 6 लिटर, फॅट 4.2", "गणेश संध्याकाळी 4 लिटर", "शंकरला 2000 दिले"],
                     "en": ["Shankar morning 6 litre fat 4.2", "Ganesh evening 4 litre", "Paid Shankar 2000"]},
    },
    "household": {
        "title": t("Household", "घर का हिसाब", "घरचा हिशोब"), "icon": "home",
        "keywords": ["ghar", "household", "home", "housewife", "grihini", "घर", "गृहिणी", "family"],
        "registers": [
            household_milk_register(),
            attendance_register("maid", t("Maid attendance", "बाई हाज़िरी", "बाई हजेरी"), t("maid", "बाई", "बाई"),
                                ["bai", "maid", "kaamwali", "maushi", "बाई", "कामवाली", "मावशी"], icon="cleaning_services",
                                salary=3000),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"),
                           ["kharcha", "kharch", "expense", "sabzi", "bijli", "gas", "khana", "खर्चा", "खर्च", "सब्जी",
                            "भाजी"], "payments"),
        ],
        "skills": ["milkman_bill", "maid_salary", "monthly_summary", "explain", "reminder", "pro_reply",
                   "today_summary", "to_english", "to_mine"],
        "pinned": ["milkman_bill", "maid_salary", "monthly_summary", "explain", "reminder"],
        "quick_questions": [
            _q("Milk this month", "इस महीने दूध", "या महिन्यात दूध", "is mahine kitna doodh"),
            _q("Maid leaves", "बाई की छुट्टी", "बाईच्या सुट्ट्या", "bai kitne din nahi aayi"),
            _q("This month's spend", "महीने का खर्चा", "महिन्याचा खर्च", "is mahine kharcha kitna"),
        ],
        "examples": {"hi": ["दूध 2 लीटर", "बाई आज नहीं आई", "सब्जी 200 खर्चा"],
                     "mr": ["दूध 2 लिटर", "बाई आज आली नाही", "भाजी 200 खर्च"],
                     "en": ["milk 2 litre", "maid didn't come today", "vegetables 200 expense"]},
    },
    "salon": {
        "title": t("Salon / parlour", "सैलून / पार्लर", "सलून / पार्लर"), "icon": "face",
        "keywords": ["salon", "saloon", "parlour", "parlor", "beauty", "barber", "nai", "सैलून", "पार्लर", "न्हावी"],
        "registers": [
            money_register("sales", t("Services", "सेवा", "सेवा"),
                           ["haircut", "facial", "shave", "service", "bikri", "galla", "kamai", "बिक्री", "कमाई"],
                           "point_of_sale"),
            udhaar_register(),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"), ["kharcha", "kharch", "expense", "खर्चा",
                                                                         "खर्च"], "payments"),
        ],
        "skills": ["pay_reminder", "thank_you", "today_summary", "pro_reply", "explain", "make_bill",
                   "to_english", "to_mine"],
        "pinned": ["pay_reminder", "thank_you", "today_summary", "pro_reply", "explain"],
        "quick_questions": [_q("Today's earnings", "आज की कमाई", "आजची कमाई", "aaj ki kamai kitni"),
                            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai")],
        "examples": {"hi": ["आज की कमाई 3200", "राजू 150 उधार"], "mr": ["आजची कमाई 3200"],
                     "en": ["today's earnings 3200"]},
    },
    "tuition": {
        "title": t("Tuition / classes", "ट्यूशन", "शिकवणी"), "icon": "school",
        "keywords": ["tuition", "coaching", "classes", "teacher", "teach", "padhata", "padhati", "ट्यूशन",
                     "कोचिंग", "क्लास", "शिकवणी"],
        "registers": [
            udhaar_register("fees", t("Fees", "फीस", "फी"), t("student", "छात्र", "विद्यार्थी")),
            attendance_register("attendance", t("Attendance", "हाज़िरी", "हजेरी"), t("student", "छात्र", "विद्यार्थी"),
                                ["bachche", "students", "student", "hazri", "बच्चे", "विद्यार्थी", "हाज़िरी"],
                                icon="groups"),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"), ["kharcha", "expense", "खर्चा", "खर्च"],
                           "payments"),
        ],
        "skills": ["pay_reminder", "pro_reply", "explain", "today_summary", "thank_you", "to_english", "to_mine"],
        "pinned": ["pay_reminder", "pro_reply", "explain", "today_summary", "thank_you"],
        "quick_questions": [_q("Fees due", "किसकी फीस बाकी", "कोणाची फी बाकी", "kiska baaki hai")],
        "examples": {"hi": ["रिया की फीस 1500 बाकी", "रिया ने 1000 दिए"], "mr": ["रियाची फी 1500 बाकी"],
                     "en": ["Riya fees 1500 due"]},
    },
    "medical": {
        "title": t("Medical store", "मेडिकल स्टोर", "मेडिकल"), "icon": "medication",
        "keywords": ["medical", "pharmacy", "chemist", "dawai", "दवाई", "मेडिकल", "औषध", "केमिस्ट"],
        "registers": [
            udhaar_register(),
            money_register("sales", t("Sales", "बिक्री", "विक्री"), ["bikri", "sale", "galla", "बिक्री", "विक्री"],
                           "point_of_sale"),
            stock_register("stock", t("Stock", "स्टॉक", "माल"), ["stock", "maal", "स्टॉक"],
                           ["tablet", "syrup", "goli", "dawai", "crocin", "dolo", "गोली", "दवाई"]),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"), ["kharcha", "expense", "खर्चा", "खर्च"],
                           "payments"),
        ],
        "skills": ["pay_reminder", "customer_hisaab", "supplier_order", "pro_reply", "explain", "make_bill",
                   "today_summary", "to_english", "to_mine"],
        "pinned": ["pay_reminder", "customer_hisaab", "supplier_order", "pro_reply", "explain"],
        "quick_questions": [_q("Today's account", "आज का हिसाब", "आजचा हिशोब", "aaj ka hisaab"),
                            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai")],
        "examples": {"hi": ["सुनील 300 उधार", "आज की बिक्री 8000"], "mr": ["सुनील 300 उधारी"],
                     "en": ["Sunil 300 udhaar"]},
    },
    "restaurant": {
        "title": t("Restaurant / dhaba / mess", "होटल / ढाबा / मेस", "हॉटेल / खानावळ / मेस"), "icon": "restaurant",
        "keywords": ["restaurant", "hotel", "dhaba", "mess", "canteen", "tiffin", "bhojanalay", "khanaval",
                     "रेस्टोरेंट", "होटल", "हॉटेल", "ढाबा", "मेस", "खानावळ", "भोजनालय", "कैंटीन", "टिफिन"],
        "registers": [
            money_register("sales", t("Sales", "बिक्री", "विक्री"),
                           ["bikri", "sale", "sales", "galla", "counter", "बिक्री", "विक्री", "गल्ला", "dhanda"],
                           "point_of_sale"),
            stock_register("stock", t("Kitchen stock", "रसोई का सामान", "स्वयंपाकघरातील माल"),
                           ["stock", "maal", "saman", "स्टॉक", "माल", "सामान"],
                           ["chawal", "rice", "tel", "oil", "pyaaz", "onion", "tamatar", "tomato", "doodh", "paneer",
                            "atta", "gas", "चावल", "तेल", "प्याज", "कांदा", "टमाटर", "दूध", "पनीर", "आटा"]),
            udhaar_register(),
            money_register("expenses", t("Expenses", "खर्चा", "खर्च"),
                           ["kharcha", "kharch", "expense", "kharche", "खर्चा", "खर्च", "bijli", "rent", "kiraya",
                            "salary", "पगार", "किराया", "भाडे"], "payments"),
        ],
        "skills": ["pay_reminder", "supplier_order", "pro_reply", "explain", "make_bill", "today_summary",
                   "to_english", "to_mine", "thank_you"],
        "pinned": ["pay_reminder", "supplier_order", "today_summary", "pro_reply", "explain"],
        "quick_questions": [_q("Today's sales", "आज की बिक्री", "आजची विक्री", "aaj ki bikri kitni"),
                            _q("Low stock", "कम सामान", "कमी माल", "kya khatam hone wala hai"),
                            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai")],
        "examples": {"hi": ["आज की बिक्री 12500", "10 किलो प्याज आया"], "mr": ["आजची विक्री 12500"],
                     "en": ["today's sales 12500"]},
    },
}

GENERIC_SKILLS = ["pro_reply", "explain", "summary", "make_bill", "reminder", "pay_reminder", "today_summary",
                  "to_english", "to_mine"]
GENERIC_PINNED = ["pro_reply", "explain", "summary", "make_bill", "reminder"]

BUSINESS_TYPES = ["kirana", "tailor", "contractor", "dairy", "salon", "tuition", "medical", "household", "restaurant",
                  "custom"]


def detect_persona(text: str) -> str | None:
    low = (text or "").lower()
    best, score = None, 0
    for key, p in PERSONAS.items():
        s = sum(1 for k in p["keywords"] if k in low)
        if s > score:
            best, score = key, s
    return best


_NAME_MARKERS = re.compile(
    r"(?:naam|name|नाम|नाव)\s+(?:hai|है|आहे)?\s*([^\s,.।]+(?:\s+[^\s,.।]+){0,3})", re.IGNORECASE)


def extract_business_name(text: str) -> str:
    """'Main kirana dukaan chalata hoon, Sai General Store' → 'Sai General Store'."""
    if not text:
        return ""
    parts = [p.strip() for p in re.split(r"[,।]", text) if p.strip()]
    if len(parts) > 1:
        tail = parts[-1]
        if not re.search(r"\b(hoon|hun|hai|हूँ|हूं|है|आहे|चालवतो|चलाता)\b", tail, re.IGNORECASE):
            return tail.strip(" .")
    m = _NAME_MARKERS.search(text)
    if m:
        return m.group(1).strip(" .")
    m = re.search(r"([A-Z][\w']+(?:\s+[A-Z][\w']+){1,4})", text)
    if m and not re.match(r"^(Main|Mera|Meri|Hum|I)\b", m.group(1)):
        return m.group(1)
    return ""


def build_profile(persona: str, words_answer: str = "") -> dict:
    """Profile JSON for a persona. 'custom' builds registers from the owner's answer to
    "Aap roz kya-kya likhte ho?" (each named thing becomes a money register)."""
    if persona in PERSONAS:
        from app.services import profiles  # finale capabilities, units, catalog (profiles/*.json)

        p = copy.deepcopy(PERSONAS[persona])
        p.pop("keywords", None)
        p["persona"] = persona
        return profiles.enrich(p, persona)
    names = [w.strip() for w in re.split(r",|aur|and|और|आणि|\n", words_answer or "") if w.strip()]
    registers = []
    for i, name in enumerate(names[:6]):
        key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or f"register_{i + 1}"
        registers.append(money_register(key, {"en": name.title(), "hi": name, "mr": name}, [name.lower()],
                                        "edit_note"))
    if not registers:
        registers = [udhaar_register(),
                     money_register("income", t("Income", "आमदनी", "उत्पन्न"),
                                    ["income", "kamai", "aamdani", "कमाई", "आमदनी"], "point_of_sale"),
                     money_register("expenses", t("Expenses", "खर्चा", "खर्च"),
                                    ["kharcha", "expense", "खर्चा", "खर्च"], "payments")]
    else:
        registers.append(udhaar_register("payments", t("Payments", "भुगतान", "पेमेंट")))
    return {
        "persona": "custom", "title": t("My business", "मेरा काम", "माझा व्यवसाय"), "icon": "work",
        "registers": registers, "skills": GENERIC_SKILLS, "pinned": GENERIC_PINNED,
        "quick_questions": [_q("Today's account", "आज का हिसाब", "आजचा हिशोब", "aaj ka hisaab"),
                            _q("Who owes?", "किसका बाकी?", "कोणाचे बाकी?", "kiska baaki hai")],
        "examples": {"hi": [f"{registers[0]['title']['hi']} 5000"], "en": [f"{registers[0]['title']['en']} 5000"]},
    }


# Devanagari languages close enough to Hindi that a Hindi label reads naturally.
VOCAB_KEYS = ("words", "present_words", "absent_words", "half_words", "in_words", "out_words", "set_words", "items")


def with_current_vocab(persona: str, key: str, kind: str, spec: dict) -> dict:
    """A stored register spec plus the words its built-in template has learned since onboarding
    (read time, no data rewrite: an older contractor notebook also understands "8 workers ne kaam kiya").
    Union only, stored words first, so nothing a business already understands is lost."""
    tpl = next((r for r in (PERSONAS.get(persona) or {}).get("registers", [])
                if r.get("key") == key and r.get("kind") == kind), None)
    if not tpl:
        return spec
    out = dict(spec)
    for k in VOCAB_KEYS:
        new = [w for w in tpl.get(k) or [] if w not in (spec.get(k) or [])]
        if new and isinstance(spec.get(k) or [], list):
            out[k] = [*(spec.get(k) or []), *new]
    return out


HINDI_LIKE = {"mai", "doi", "brx", "sa", "ne", "kok", "hi"}


def title_in(d: dict | str, lang: str) -> str:
    if isinstance(d, str):
        return d
    if d.get(lang):
        return d[lang]
    if lang in HINDI_LIKE and d.get("hi"):
        return d["hi"]
    return d.get("en") or next(iter(d.values()), "")
