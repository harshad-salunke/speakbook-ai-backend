"""Business catalog: reusable modules and sheet templates, and which ones each business type
turns on. This is configuration, not code paths: a new business category is a new entry in
BUSINESS_TYPES, a new capability is a new entry in MODULES, a new sheet is a new entry in
SHEET_TEMPLATES. The Business Configuration Agent reads only this file to set a business up.

Three platform layers (PRD "Platform architecture"):
  A. common    - modules every business can use (customers, sales, expenses, credit)
  B. business  - modules only some business types activate (inventory, appointments, ...)
  C. intelligence reads every active module; it has no sheets of its own.

Sheet sources:
  register - a view over an existing voice register (entries); rows are added by voice/ledger
  people   - the shared people table (customers, suppliers, workers) with live balances
  table    - generic rows stored in sheet_rows, validated against the sheet's columns
"""

from app.services.personas import t

COLUMN_TYPES = {"text", "number", "money", "date", "enum", "phone", "bool", "link"}


def col(key: str, title: dict, type: str = "text", required: bool = False, **kw) -> dict:
    c = {"key": key, "title": title, "type": type, "required": required}
    c.update(kw)
    return c


NAME = col("name", t("Name", "नाम", "नाव"), required=True)
PHONE = col("phone", t("Phone", "फ़ोन", "फोन"), "phone")
NOTES = col("notes", t("Notes", "नोट", "टीप"))

# ── Sheet templates (type "table" unless noted) ───────────────────────────────────────────
SHEET_TEMPLATES: dict[str, dict] = {
    "customers": {
        "title": t("Customers", "ग्राहक", "ग्राहक"), "icon": "people_alt", "source": "people",
        "columns": [NAME, PHONE, col("balance", t("Balance", "बाकी", "बाकी"), "money", readonly=True)],
    },
    "products": {
        "title": t("Products", "सामान सूची", "माल यादी"), "icon": "category",
        "columns": [
            NAME,
            col("category", t("Category", "श्रेणी", "प्रकार")),
            col("unit", t("Unit", "इकाई", "एकक"), "enum", options=["kg", "g", "litre", "ml", "piece", "packet", "box", "strip"]),
            col("cost_price", t("Cost price", "ख़रीद दाम", "खरेदी किंमत"), "money", min=0, max=10_000_000),
            col("selling_price", t("Selling price", "बिक्री दाम", "विक्री किंमत"), "money", min=0, max=10_000_000),
            col("reorder_level", t("Reorder at", "कम होने पर मँगाएँ", "कमी पातळी"), "number", min=0, max=100_000),
        ],
    },
    "suppliers": {
        "title": t("Suppliers", "सप्लायर", "पुरवठादार"), "icon": "local_shipping",
        "columns": [
            NAME, PHONE,
            col("supplies", t("Supplies", "क्या देता है", "काय पुरवतो")),
            col("payment_terms", t("Payment terms", "भुगतान शर्त", "पेमेंट अटी"), "enum",
                options=["cash", "7 days", "15 days", "30 days"]),
        ],
    },
    "purchases": {
        "title": t("Purchases", "ख़रीद", "खरेदी"), "icon": "shopping_cart",
        "columns": [
            col("date", t("Date", "तारीख", "तारीख"), "date", required=True),
            col("supplier", t("Supplier", "सप्लायर", "पुरवठादार"), "link", target="suppliers"),
            col("product", t("Product", "सामान", "माल"), "link", target="products"),
            col("qty", t("Quantity", "मात्रा", "संख्या"), "number", min=0, max=1_000_000),
            col("amount", t("Amount", "रकम", "रक्कम"), "money", required=True, min=0, max=100_000_000),
            col("invoice_no", t("Invoice no.", "बिल नंबर", "बिल क्रमांक")),
        ],
    },
    "expiry": {
        "title": t("Expiry tracking", "एक्सपायरी", "मुदत संपणे"), "icon": "event_busy",
        "columns": [
            col("product", t("Product", "सामान", "माल"), "link", target="products", required=True),
            col("batch", t("Batch", "बैच", "बॅच")),
            col("qty", t("Quantity", "मात्रा", "संख्या"), "number", min=0, max=1_000_000),
            col("expiry_date", t("Expiry date", "एक्सपायरी तारीख", "मुदत तारीख"), "date", required=True),
        ],
    },
    "services": {
        "title": t("Services", "सेवाएँ", "सेवा"), "icon": "spa",
        "columns": [
            NAME,
            col("price", t("Price", "दाम", "किंमत"), "money", min=0, max=1_000_000),
            col("duration_min", t("Minutes", "मिनट", "मिनिटे"), "number", min=0, max=600),
        ],
    },
    "employees": {
        "title": t("Employees", "कर्मचारी", "कर्मचारी"), "icon": "badge",
        "columns": [
            NAME, PHONE,
            col("role", t("Role", "काम", "काम")),
            col("salary", t("Monthly salary", "मासिक वेतन", "मासिक पगार"), "money", min=0, max=10_000_000),
            col("commission_pct", t("Commission %", "कमीशन %", "कमिशन %"), "number", min=0, max=100),
        ],
    },
    "appointments": {
        "title": t("Appointments", "अपॉइंटमेंट", "अपॉइंटमेंट"), "icon": "event",
        "columns": [
            col("date", t("Date", "तारीख", "तारीख"), "date", required=True),
            col("time", t("Time", "समय", "वेळ")),
            col("customer", t("Customer", "ग्राहक", "ग्राहक"), "text", required=True),
            col("service", t("Service", "सेवा", "सेवा"), "link", target="services"),
            col("staff", t("Staff", "कर्मचारी", "कर्मचारी"), "link", target="employees"),
            col("status", t("Status", "स्थिति", "स्थिती"), "enum", options=["booked", "done", "no_show", "cancelled"]),
            col("amount", t("Amount", "रकम", "रक्कम"), "money", min=0, max=1_000_000),
        ],
    },
    "sites": {
        "title": t("Sites", "साइट", "साइट"), "icon": "location_city",
        "columns": [
            NAME,
            col("client", t("Client", "क्लाइंट", "क्लायंट")),
            col("start_date", t("Start date", "शुरू", "सुरुवात"), "date"),
            col("budget", t("Budget", "बजट", "बजेट"), "money", min=0, max=1_000_000_000),
            col("status", t("Status", "स्थिति", "स्थिती"), "enum", options=["planned", "running", "done", "on_hold"]),
        ],
    },
    "students": {
        "title": t("Students", "छात्र", "विद्यार्थी"), "icon": "school",
        "columns": [
            NAME, PHONE,
            col("class", t("Class", "कक्षा", "इयत्ता")),
            col("monthly_fee", t("Monthly fee", "मासिक फीस", "मासिक फी"), "money", min=0, max=1_000_000),
        ],
    },
}

# ── Modules: a capability = sheets + KPIs + operational workflows ──────────────────────────
MODULES: dict[str, dict] = {
    # Layer A: common capabilities
    "customers": {"layer": "common", "title": t("Customers", "ग्राहक", "ग्राहक"), "sheets": ["customers"],
                  "workflows": ["collect_dues"]},
    "sales": {"layer": "common", "title": t("Sales", "बिक्री", "विक्री"), "registers": ["sales", "income"],
              "workflows": []},
    "expenses": {"layer": "common", "title": t("Expenses", "खर्चा", "खर्च"), "registers": ["expenses"],
                 "workflows": []},
    "credit": {"layer": "common", "title": t("Credit (udhaar)", "उधार", "उधारी"),
               "registers": ["udhaar", "payments", "fees", "client_payments", "farmer_payments"],
               "workflows": ["collect_dues"]},
    # Layer B: business-specific modules
    "inventory": {"layer": "business", "title": t("Inventory", "स्टॉक", "माल"), "sheets": ["products"],
                  "registers": ["stock", "material"], "workflows": ["reorder_low_stock"]},
    "purchasing": {"layer": "business", "title": t("Purchasing", "ख़रीद", "खरेदी"),
                   "sheets": ["suppliers", "purchases"], "requires": ["inventory"], "workflows": ["reorder_low_stock"]},
    "expiry_tracking": {"layer": "business", "title": t("Expiry tracking", "एक्सपायरी", "मुदत"),
                        "sheets": ["expiry"], "requires": ["inventory"], "workflows": ["clear_expiring"]},
    "appointments": {"layer": "business", "title": t("Appointments", "अपॉइंटमेंट", "अपॉइंटमेंट"),
                     "sheets": ["services", "appointments"], "workflows": ["todays_appointments"]},
    "staff": {"layer": "business", "title": t("Staff", "कर्मचारी", "कर्मचारी"), "sheets": ["employees"],
              "registers": ["labour", "maid"], "workflows": []},
    "tailoring": {"layer": "business", "title": t("Orders & measurements", "ऑर्डर और नाप", "ऑर्डर व माप"),
                  "registers": ["measurements", "orders"], "workflows": ["deliveries_due"]},
    "site_management": {"layer": "business", "title": t("Sites", "साइट", "साइट"), "sheets": ["sites"],
                        "registers": ["labour", "material"], "workflows": ["reorder_low_stock"]},
    "milk_collection": {"layer": "business", "title": t("Milk collection", "दूध संकलन", "दूध संकलन"),
                        "registers": ["milk", "rates"], "workflows": []},
    "classes": {"layer": "business", "title": t("Students & fees", "छात्र और फीस", "विद्यार्थी व फी"),
                "sheets": ["students"], "registers": ["attendance"], "workflows": ["collect_dues"]},
    "household": {"layer": "business", "title": t("Home accounts", "घर का हिसाब", "घरचा हिशोब"),
                  "registers": ["milk", "maid"], "workflows": []},
}

# Capability flags a module turns on (PLAN U1). A business type's preset already sets the flags of its
# essential modules (profiles/<type>.json or derived from registers), so these count only for a module
# the owner enables on top: a tailor who also sells cloth gets `stock` with no code change.
MODULE_CAPABILITIES: dict[str, list[str]] = {
    "credit": ["customer_credit", "supplier_payable"],
    "inventory": ["stock", "purchase_scan"],
    "purchasing": ["purchase_scan"],
    "appointments": ["appointments"],
    "staff": ["labour_attendance"],
    "tailoring": ["orders_with_measurements"],
    "site_management": ["sites", "labour_attendance"],
    "milk_collection": ["milk_collection"],
}


def module_capabilities(persona: str, active: list[str]) -> dict[str, bool]:
    """Flags from the modules a business has beyond its type's essential set."""
    essential = set(business_type(persona)["essential"])
    return {flag: True for m in active if m not in essential for flag in MODULE_CAPABILITIES.get(m, [])}


# ── Business types: which modules are essential (on by default) and which may be suggested ─
BUSINESS_TYPES: dict[str, dict] = {
    "kirana": {"essential": ["customers", "credit", "sales", "expenses", "inventory", "purchasing", "expiry_tracking"],
               "optional": ["staff"]},
    "medical": {"essential": ["customers", "credit", "sales", "expenses", "inventory", "purchasing", "expiry_tracking"],
                "optional": ["staff"]},
    "salon": {"essential": ["customers", "credit", "sales", "expenses", "appointments", "staff"],
              "optional": ["inventory"]},
    "tailor": {"essential": ["customers", "credit", "tailoring"], "optional": ["expenses", "staff"]},
    "contractor": {"essential": ["credit", "expenses", "site_management", "staff"],
                   "optional": ["purchasing", "inventory"]},
    "dairy": {"essential": ["credit", "milk_collection"], "optional": ["customers", "expenses"]},
    "tuition": {"essential": ["credit", "expenses", "classes"], "optional": ["customers"]},
    "household": {"essential": ["household", "expenses"], "optional": []},
    "restaurant": {"essential": ["credit", "sales", "expenses", "inventory", "purchasing"],
                   "optional": ["customers", "staff"]},
    "custom": {"essential": ["customers", "credit", "sales", "expenses"], "optional": ["inventory", "staff", "appointments"]},
}

# ── New-notebook examples: what the owner could say, in the trade's own words ─────────────
# Shown in the "New notebook" box (GET /v1/config `notebook_examples`, in the owner's language). Phrased
# so the no-AI rule understands them too ("new notebook X with columns a, b"). Notebooks the type
# already gets from its modules are not repeated here. A type with no entry uses "custom".
def _nb(en: str, hi: str, mr: str) -> dict:
    return t(en, hi, mr)


NOTEBOOK_EXAMPLES: dict[str, list[dict]] = {
    "kirana": [
        _nb("New notebook Home delivery with columns customer, address, items, amount",
            "नई नोटबुक होम डिलीवरी जिसमें ग्राहक, पता, सामान, रकम",
            "नवीन वही होम डिलिव्हरी ज्यात ग्राहक, पत्ता, सामान, रक्कम"),
        _nb("New notebook Empty bottles with columns customer, bottles given, bottles returned",
            "नई नोटबुक खाली बोतल जिसमें ग्राहक, दी गई बोतल, वापस आई बोतल",
            "नवीन वही रिकाम्या बाटल्या ज्यात ग्राहक, दिलेल्या बाटल्या, परत आलेल्या बाटल्या"),
    ],
    "medical": [
        _nb("New notebook Prescriptions with columns patient, doctor, medicine, date",
            "नई नोटबुक पर्ची जिसमें मरीज़, डॉक्टर, दवा, तारीख",
            "नवीन वही प्रिस्क्रिप्शन ज्यात रुग्ण, डॉक्टर, औषध, तारीख"),
        _nb("New notebook Medicine returns with columns medicine, batch, quantity, supplier",
            "नई नोटबुक दवा वापसी जिसमें दवा, बैच, मात्रा, सप्लायर",
            "नवीन वही औषध परतावा ज्यात औषध, बॅच, प्रमाण, सप्लायर"),
    ],
    "salon": [
        _nb("New notebook Memberships with columns customer, plan, start date, amount",
            "नई नोटबुक मेंबरशिप जिसमें ग्राहक, प्लान, शुरू की तारीख, रकम",
            "नवीन वही सभासदत्व ज्यात ग्राहक, प्लॅन, सुरुवात तारीख, रक्कम"),
        _nb("New notebook Product use with columns product, quantity, date",
            "नई नोटबुक प्रोडक्ट खपत जिसमें प्रोडक्ट, मात्रा, तारीख",
            "नवीन वही उत्पादन वापर ज्यात उत्पादन, प्रमाण, तारीख"),
    ],
    "tailor": [
        _nb("New notebook Alterations with columns customer, item, change, due date, charge",
            "नई नोटबुक अल्टरेशन जिसमें ग्राहक, कपड़ा, बदलाव, देने की तारीख, चार्ज",
            "नवीन वही अल्टरेशन ज्यात ग्राहक, कपडा, बदल, देण्याची तारीख, शुल्क"),
        _nb("New notebook Cloth stock with columns cloth, colour, metres, rate",
            "नई नोटबुक कपड़ा स्टॉक जिसमें कपड़ा, रंग, मीटर, रेट",
            "नवीन वही कापड साठा ज्यात कापड, रंग, मीटर, दर"),
    ],
    "contractor": [
        _nb("New notebook Machinery rent with columns machine, site, days, rent",
            "नई नोटबुक मशीन किराया जिसमें मशीन, साइट, दिन, किराया",
            "नवीन वही यंत्र भाडे ज्यात यंत्र, साइट, दिवस, भाडे"),
        _nb("New notebook Site visits with columns site, date, work done, notes",
            "नई नोटबुक साइट विज़िट जिसमें साइट, तारीख, हुआ काम, नोट",
            "नवीन वही साइट भेट ज्यात साइट, तारीख, झालेले काम, टीप"),
    ],
    "dairy": [
        _nb("New notebook Cattle feed with columns farmer, bags, rate, date",
            "नई नोटबुक पशु आहार जिसमें किसान, बोरी, रेट, तारीख",
            "नवीन वही पशुखाद्य ज्यात शेतकरी, पोती, दर, तारीख"),
        _nb("New notebook Milk sold with columns date, litres, fat, amount",
            "नई नोटबुक दूध बिक्री जिसमें तारीख, लीटर, फैट, रकम",
            "नवीन वही दूध विक्री ज्यात तारीख, लिटर, फॅट, रक्कम"),
    ],
    "tuition": [
        _nb("New notebook Test marks with columns student, subject, marks, date",
            "नई नोटबुक टेस्ट नंबर जिसमें छात्र, विषय, नंबर, तारीख",
            "नवीन वही चाचणी गुण ज्यात विद्यार्थी, विषय, गुण, तारीख"),
    ],
    "household": [
        _nb("New notebook Bills to pay with columns bill, due date, amount",
            "नई नोटबुक भरने के बिल जिसमें बिल, आखिरी तारीख, रकम",
            "नवीन वही भरायची बिले ज्यात बिल, शेवटची तारीख, रक्कम"),
    ],
    "restaurant": [
        _nb("New notebook Table bookings with columns customer, phone, date, people",
            "नई नोटबुक टेबल बुकिंग जिसमें ग्राहक, फ़ोन, तारीख, लोग",
            "नवीन वही टेबल बुकिंग ज्यात ग्राहक, फोन, तारीख, लोक"),
        _nb("New notebook Wastage with columns item, quantity, reason",
            "नई नोटबुक बर्बादी जिसमें सामान, मात्रा, कारण",
            "नवीन वही वाया गेलेले ज्यात सामान, प्रमाण, कारण"),
    ],
    "custom": [
        _nb("New notebook Repairs with columns customer, item, date, charge",
            "नई नोटबुक रिपेयर जिसमें ग्राहक, सामान, तारीख, चार्ज",
            "नवीन वही दुरुस्ती ज्यात ग्राहक, वस्तू, तारीख, शुल्क"),
        _nb("New notebook Deliveries with columns customer, address, date, amount",
            "नई नोटबुक डिलीवरी जिसमें ग्राहक, पता, तारीख, रकम",
            "नवीन वही डिलिव्हरी ज्यात ग्राहक, पत्ता, तारीख, रक्कम"),
    ],
}


def notebook_examples(persona: str) -> list[dict]:
    return NOTEBOOK_EXAMPLES.get(persona) or NOTEBOOK_EXAMPLES["custom"]


# ── Insight lenses: what each business type should see first, in its own words ────────────
# The analytics engine computes every KPI the data supports; a lens only picks the order
# (`headline` first: Home shows the first four), renames KPIs into the trade's vocabulary
# (`labels`) and says whether the business earns money (`income`: households and milk centres
# that only pay farmers get no "income is falling" or sales-forecast insights). Configuration,
# not code paths: a new business type adds a lens here.
INSIGHT_LENSES: dict[str, dict] = {
    # Shops keep "Money in": it includes udhaar paid back, so calling it "Sales" would be wrong.
    "kirana": {"headline": ["money_in", "receivable", "net", "low_stock"]},
    "medical": {"headline": ["money_in", "receivable", "low_stock", "net"]},
    "salon": {
        "headline": ["money_in", "bookings", "avg_day", "receivable"],
        "labels": {"money_in": t("Earnings", "कमाई", "कमाई"), "avg_day": t("Earnings per day", "रोज़ की कमाई", "रोजची कमाई")},
    },
    "tailor": {
        "headline": ["pending_orders", "orders_late", "money_in", "receivable"],
        "labels": {"money_in": t("Payments received", "मिले पैसे", "मिळालेले पैसे")},
    },
    "contractor": {
        "headline": ["worker_days", "money_out", "receivable", "low_stock"],
        "labels": {"worker_days": t("Labour days", "मजदूर दिन", "मजूर दिवस"),
                   "money_out": t("Spent on site", "साइट पर खर्च", "साइटवर खर्च"),
                   "money_in": t("Received from clients", "क्लाइंट से मिला", "क्लायंटकडून मिळाले"),
                   "receivable": t("Client dues", "क्लाइंट बाकी", "क्लायंट बाकी"),
                   "low_stock": t("Material running low", "कम माल", "कमी साहित्य")},
    },
    "dairy": {
        "headline": ["litres", "suppliers", "payable", "avg_fat"],
        "labels": {"money_out": t("Paid to farmers", "किसानों को दिया", "शेतकऱ्यांना दिले"),
                   "payable": t("To pay farmers", "किसानों को देना", "शेतकऱ्यांना देणे")},
        "income": False,
    },
    "tuition": {
        "headline": ["receivable", "money_in", "attendance_rate", "money_out"],
        "labels": {"receivable": t("Fees due", "बाकी फीस", "बाकी फी"),
                   "money_in": t("Fees collected", "मिली फीस", "मिळालेली फी")},
    },
    "household": {
        "headline": ["money_out", "avg_spend", "absent_days", "worker_days"],
        "labels": {"money_out": t("Spent", "खर्च", "खर्च"),
                   "absent_days": t("Maid leave days", "बाई की छुट्टी", "बाईच्या सुट्ट्या"),
                   "worker_days": t("Maid days worked", "बाई के दिन", "बाईचे दिवस")},
        "income": False,
    },
    "restaurant": {
        "headline": ["money_in", "money_out", "net", "payable"],
        "labels": {"money_in": t("Sales", "बिक्री", "विक्री"),
                   "money_out": t("Kitchen and other costs", "रसोई और दूसरे खर्च", "स्वयंपाकघर व इतर खर्च"),
                   "low_stock": t("Kitchen stock running low", "कम रसोई का सामान", "कमी स्वयंपाकघरातील माल")},
    },
    "custom": {"headline": ["money_in", "money_out", "receivable", "net"]},
}


def insight_lens(persona: str) -> dict:
    lens = INSIGHT_LENSES.get(persona) or INSIGHT_LENSES["custom"]
    return {"headline": lens.get("headline", []), "labels": lens.get("labels", {}),
            "income": lens.get("income", True)}


# Words in the owner's speech or data that suggest an optional module is needed.
MODULE_SIGNALS: dict[str, list[str]] = {
    "inventory": ["stock", "maal", "item", "product", "सामान", "स्टॉक", "माल"],
    "purchasing": ["supplier", "purchase", "kharida", "mangaya", "सप्लायर", "ख़रीद", "खरीद", "खरेदी"],
    "expiry_tracking": ["expiry", "expire", "batch", "एक्सपायरी", "मुदत"],
    "appointments": ["appointment", "booking", "slot", "अपॉइंटमेंट", "बुकिंग"],
    "staff": ["staff", "employee", "worker", "salary", "karmachari", "कर्मचारी", "पगार", "वेतन"],
    "expenses": ["kharcha", "expense", "खर्चा", "खर्च"],
    "customers": ["customer", "grahak", "ग्राहक"],
}


# The module that makes a business "one of" a type, for anything matched by type (schemes, PLAN U1 K11):
# a kirana that turns on tailoring is also a tailor. Types without one (kirana, medical, custom) match by
# their own type only, because their modules are shared by many types.
SIGNATURE_MODULE: dict[str, str] = {"tailor": "tailoring", "contractor": "site_management", "dairy": "milk_collection",
                                    "salon": "appointments", "tuition": "classes", "household": "household"}


def matches_types(persona: str, modules: list[str], types: list[str] | None) -> bool:
    """Does a business (its type and active modules) belong to any of `types`?"""
    types = list(types or [])
    return persona in types or any(SIGNATURE_MODULE.get(ty) in modules for ty in types if ty in SIGNATURE_MODULE)


def business_type(persona: str) -> dict:
    return BUSINESS_TYPES.get(persona) or BUSINESS_TYPES["custom"]


def resolve_modules(keys: list[str]) -> list[str]:
    """Keys plus their requirements, catalog order, unknown keys dropped."""
    want = set()
    stack = list(keys)
    while stack:
        k = stack.pop()
        if k in MODULES and k not in want:
            want.add(k)
            stack.extend(MODULES[k].get("requires", []))
    return [k for k in MODULES if k in want]


def module_for_register(register_key: str, modules: list[str]) -> str:
    for m in modules:
        if register_key in MODULES[m].get("registers", []):
            return m
    return "custom"


def template_sheets(modules: list[str]) -> list[str]:
    out: list[str] = []
    for m in modules:
        for s in MODULES[m].get("sheets", []):
            if s not in out:
                out.append(s)
    return out
