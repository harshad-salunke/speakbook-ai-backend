"""Bills, statements, labour bills and order slips → PDF (WeasyPrint + Jinja2 + Noto fonts).

When WeasyPrint is not installed (plain Windows dev) the same page is stored as HTML, which
still opens and shares fine. Files go to Supabase Storage when SUPABASE_SERVICE_KEY is set,
otherwise to STORAGE_DIR. Public links are short and signed: /d/<id>.<sig>.
"""

import hashlib
import hmac
import logging
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import httpx
import segno
from jinja2 import Environment, select_autoescape

from app.core.clock import now_ist
from app.core.config import get_settings
from app.services import pdf_words
from app.services.calc import IST
from app.services.numbers import fmt_money, fmt_num

settings = get_settings()
log = logging.getLogger("speakbook")

try:  # optional: needs Pango
    from weasyprint import HTML as _WeasyHTML  # type: ignore
except Exception:  # pragma: no cover - depends on host libraries
    _WeasyHTML = None

TITLES = {
    "bill": {"hi": "बिल", "mr": "बिल", "en": "Bill"},
    "slip": {"hi": "ऑर्डर पर्ची", "mr": "ऑर्डर पावती", "en": "Order slip"},
    "statement": {"hi": "हिसाब", "mr": "हिशोब", "en": "Statement"},
    "labour_bill": {"hi": "मजदूरी बिल", "mr": "मजुरी बिल", "en": "Labour bill"},
    "sale_bill": {"hi": "बिल", "mr": "बिल", "en": "Bill"},
    "buyer_bill": {"hi": "दूध बिल", "mr": "दूध बिल", "en": "Milk bill"},
    "tailor_bill": {"hi": "सिलाई बिल", "mr": "शिलाई बिल", "en": "Stitching bill"},
    "order_slip": {"hi": "ऑर्डर पर्ची", "mr": "ऑर्डर पावती", "en": "Order slip"},
    "quotation": {"hi": "कोटेशन", "mr": "कोटेशन", "en": "Quotation"},
    "client_bill": {"hi": "रनिंग बिल", "mr": "रनिंग बिल", "en": "Running bill"},
    "farmer_statement": {"hi": "किसान हिसाब", "mr": "शेतकरी हिशोब", "en": "Farmer statement"},
    "monthly_report": {"hi": "मासिक रिपोर्ट", "mr": "मासिक अहवाल", "en": "Monthly report"},
}
LABELS = {
    "item": {"hi": "सामान", "mr": "माल", "en": "Item"}, "qty": {"hi": "मात्रा", "mr": "नग", "en": "Qty"},
    "rate": {"hi": "रेट", "mr": "दर", "en": "Rate"}, "amount": {"hi": "रकम", "mr": "रक्कम", "en": "Amount"},
    "total": {"hi": "कुल", "mr": "एकूण", "en": "Total"}, "paid": {"hi": "जमा", "mr": "जमा", "en": "Paid"},
    "due": {"hi": "बाकी", "mr": "बाकी", "en": "Due"}, "date": {"hi": "तारीख", "mr": "तारीख", "en": "Date"},
    "pay_upi": {"hi": "UPI से भुगतान करें", "mr": "UPI ने पैसे भरा", "en": "Pay by UPI"},
    "name": {"hi": "नाम", "mr": "नाव", "en": "To"},
}
# PDFs in the main languages beyond hi / mr / en (bn, ta, te, gu, kn): pdf_words.PDF_LANGS.
pdf_words.merge(TITLES, "t")
pdf_words.merge(LABELS, "l")

_TEMPLATE = """<!doctype html><html lang="{{ lang }}" dir="{{ 'rtl' if rtl else 'ltr' }}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ title }} · {{ shop }}</title>
<style>
@page { size: A5; margin: 14mm; }
* { box-sizing: border-box; }
body { font-family: 'Noto Sans', 'Noto Sans Devanagari', 'Noto Sans Bengali', 'Noto Sans Gujarati',
  'Noto Sans Gurmukhi', 'Noto Sans Tamil', 'Noto Sans Telugu', 'Noto Sans Kannada', 'Noto Sans Malayalam',
  'Noto Sans Oriya', 'Noto Nastaliq Urdu', 'Plus Jakarta Sans', sans-serif; color: #14213D; margin: 0;
  background: #FBF7EF; }
.sheet { max-width: 560px; margin: 0 auto; padding: 24px; background: #FBF7EF;
  background-image: repeating-linear-gradient(#FBF7EF 0 31px, #E9E1D2 31px 32px); }
h1 { font-size: 22px; margin: 0; } .muted { color: #5B6475; font-size: 13px; }
.head { display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #14213D;
  padding-bottom: 10px; margin-bottom: 14px; }
.tag { background: {{ accent_bg }}; color: {{ accent_fg }}; border-radius: 999px; padding: 4px 12px; font-weight: 700; font-size: 13px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th { text-align: left; color: #5B6475; font-weight: 600; border-bottom: 1px solid #E9E1D2; padding: 6px 4px; }
td { padding: 7px 4px; border-bottom: 1px solid #E9E1D2; }
.num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
.totals td { border: none; padding: 4px; } .grand { font-size: 20px; font-weight: 800; }
.due { color: #C2410C; } .paid { color: #2E7D4F; }
.formula { margin-top: 10px; font-size: 13px; color: #5B6475; font-variant-numeric: tabular-nums; }
.qr { margin-top: 18px; display: flex; gap: 14px; align-items: center; }
.qr img { width: 120px; height: 120px; background: #fff; padding: 6px; border-radius: 12px; }
.foot { margin-top: 18px; font-size: 11px; color: #5B6475; text-align: center; }
{{ layout_css }}</style></head><body><div class="sheet">
<div class="head"><div>{% if logo %}<img src="{{ logo }}" alt="" style="height:40px;max-width:160px;margin-bottom:6px;display:block">{% endif %}<h1>{{ shop }}</h1><div class="muted">{{ place }}{% if phone %} · {{ phone }}{% endif %}</div></div>
<div class="tag">{{ title }}{% if number %} {{ number }}{% endif %}</div></div>
<div class="muted">{{ person_label }} <b style="color:#14213D">{{ person or '-' }}</b> · {{ date_label }} {{ date }}{% if period %} · {{ period }}{% endif %}</div>
<table style="margin-top:12px"><thead><tr>{% for h in headers %}<th class="{{ 'num' if loop.index > 1 else '' }}">{{ h }}</th>{% endfor %}</tr></thead>
<tbody>{% for row in rows %}<tr>{% for c in row %}<td class="{{ 'num' if loop.index > 1 else '' }}">{{ c }}</td>{% endfor %}</tr>{% endfor %}</tbody></table>
<table class="totals" style="margin-top:8px">
{% if gross is not none %}<tr><td>{{ L.total }}</td><td class="num">{{ gross }}</td></tr>{% endif %}
{% for label, value in extras %}<tr><td>{{ label }}</td><td class="num">{{ value }}</td></tr>{% endfor %}
{% if paid %}<tr><td class="paid">{{ L.paid }}</td><td class="num paid">{{ paid }}</td></tr>{% endif %}
<tr><td class="grand {{ 'due' if due_positive else '' }}">{{ L.due }}</td><td class="num grand {{ 'due' if due_positive else '' }}">{{ due }}</td></tr>
</table>
{% if formula %}<div class="formula">{{ formula }}</div>{% endif %}
{% for n in notes %}<div class="muted" style="margin-top:6px">{{ n }}</div>{% endfor %}
{% if qr %}<div class="qr"><img src="{{ qr }}" alt="UPI QR"><div><b>{{ L.pay_upi }}</b><div class="muted">{{ upi }}</div></div></div>{% endif %}
{% if footer_note %}<div class="muted" style="margin-top:6px">{{ footer_note }}</div>{% endif %}
{% if footer %}<div class="foot">{{ footer }}</div>{% endif %}</div></body></html>"""

_env = Environment(autoescape=select_autoescape(["html"]))
_tpl = _env.from_string(_TEMPLATE)


def _l(d: dict, lang: str) -> str:
    return d.get(lang) or d.get("hi" if lang in ("mai", "doi", "brx", "sa", "ne", "kok") else "en") or d["en"]


def upi_qr_data_uri(upi_id: str, name: str, amount: float) -> str:
    if not upi_id or amount <= 0:
        return ""
    uri = f"upi://pay?pa={upi_id}&pn={quote(name[:40])}&am={amount:.2f}&cu=INR"
    return segno.make(uri, error="m").svg_data_uri(scale=4, dark="#14213D")


# Bill colours (PLAN U5, Settings › Bill design): 8 named, contrast-checked accents, or a custom hex.
INK, WHITE = "#14213D", "#FFFFFF"
PALETTE = {"turmeric": "#F2A71B", "sindoor": "#C2410C", "leaf": "#2E7D4F", "indigo": "#3949AB",
           "plum": "#8E24AA", "teal": "#00796B", "sky": "#1565C0", "ink": INK}
_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _lum(hex_: str) -> float:
    def ch(x: int) -> float:
        c = x / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (int(hex_[i:i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a: str, b: str) -> float:
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def accent(color: str) -> tuple[str, str]:
    """(badge background, text colour) for a palette name or #RRGGBB; text is ink or white, whichever
    reads better. Unknown / unreadable colours fall back to today's turmeric badge."""
    bg = PALETTE.get(str(color or "").lower()) or (color if _HEX.match(str(color or "")) else PALETTE["turmeric"])
    fg = INK if contrast(bg, INK) >= contrast(bg, WHITE) else WHITE
    if max(contrast(bg, INK), contrast(bg, WHITE)) < 4.5:
        return PALETTE["turmeric"], INK
    return bg, fg


# Bill layouts (PLAN U5): CSS added after the classic sheet. "classic" adds nothing, so every bill
# made before (and every business that keeps the default) renders exactly as before.
LAYOUTS = {
    "classic": "",
    # compact: plain white, tighter, for phones and WhatsApp
    "compact": """
@page { size: A6; margin: 8mm; }
.sheet { background: #FFFFFF; background-image: none; padding: 12px; }
body { background: #FFFFFF; } h1 { font-size: 18px; } table { font-size: 13px; } td, th { padding: 4px 2px; }
.qr img { width: 96px; height: 96px; }""",
    # thermal: 80 mm receipt printers, black on white, no colour or lines
    "thermal": """
@page { size: 80mm auto; margin: 3mm; }
body, .sheet { background: #FFFFFF; background-image: none; color: #000000; }
.sheet { max-width: 74mm; padding: 0; }
.head { display: block; border-bottom: 1px dashed #000000; } h1 { font-size: 15px; text-align: center; }
.tag { background: none; color: #000000; padding: 0; display: block; text-align: center; }
table { font-size: 11px; } th, td { border-bottom: none; padding: 2px 0; color: #000000; }
.muted, .formula, .foot { color: #000000; font-size: 10px; } .grand { font-size: 14px; }
.due, .paid { color: #000000; } .qr img { width: 30mm; height: 30mm; }""",
    # modern: white page, a band of the bill colour across the top, logo and shop name on it
    "modern": """
body, .sheet { background: #FFFFFF; background-image: none; }
.head { background: __ACCENT_BG__; color: __ACCENT_FG__; margin: -24px -24px 16px; padding: 20px 24px;
  border-bottom: none; align-items: center; }
.head h1 { color: __ACCENT_FG__; letter-spacing: 0.3px; } .head .muted { color: __ACCENT_FG__; opacity: 0.85; }
.tag { background: __ACCENT_FG__; color: __ACCENT_BG__; }
th { color: #14213D; border-bottom: 2px solid __ACCENT_BG__; text-transform: uppercase; font-size: 11px; letter-spacing: 0.5px; }
.grand { border-top: 2px solid __ACCENT_BG__; padding-top: 8px; }""",
    # minimal: white, no ruled paper, thin rules, a colour line under the header only
    "minimal": """
body, .sheet { background: #FFFFFF; background-image: none; }
.sheet { padding: 28px; } h1 { font-size: 20px; font-weight: 600; }
.head { border-bottom: 1px solid __ACCENT_BG__; }
.tag { background: none; color: #14213D; border: 1px solid #14213D; }
th { font-weight: 500; font-size: 12px; } td, th { border-bottom-color: #EEEEEE; }
.grand { font-size: 18px; font-weight: 700; }""",
}
LAYOUT_ORDER = ("classic", "modern", "minimal", "compact", "thermal")  # the gallery order (app: Bill designs)
# Typography (opt-in): "sans" adds nothing (today's look); "serif" uses the Noto Serif families (fonts-noto-core)
FONTS = {
    "sans": "",
    "serif": """
body { font-family: 'Noto Serif', 'Noto Serif Devanagari', 'Noto Serif Bengali', 'Noto Serif Gujarati',
  'Noto Serif Gurmukhi', 'Noto Serif Tamil', 'Noto Serif Telugu', 'Noto Serif Kannada', 'Noto Serif Malayalam',
  'Noto Sans Oriya', 'Noto Nastaliq Urdu', 'Noto Sans', 'Noto Sans Devanagari', serif; }""",
}


LOGO_MAX = 200_000  # bytes; a logo is printed about 40 px high
LOGO_TYPES = {bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]): ("png", "image/png"),
              bytes([0xFF, 0xD8, 0xFF]): ("jpg", "image/jpeg")}


def logo_kind(data: bytes) -> tuple[str, str] | None:
    """(extension, mime) of a PNG or JPEG by its first bytes, else None (the name / header is not trusted)."""
    return next((v for magic, v in LOGO_TYPES.items() if data.startswith(magic)), None)


async def logo_data_uri(storage_path: str) -> str:
    """The logo inlined in the bill (works in the HTML preview and the PDF); "" when it cannot be read."""
    import base64

    try:
        data = await load_raw(storage_path)
    except Exception:  # a missing logo never breaks a bill
        return ""
    kind = logo_kind(data or b"")
    return f"data:{kind[1]};base64,{base64.b64encode(data).decode()}" if kind else ""


def valid_color(color: str) -> bool:
    if str(color).lower() in PALETTE:
        return True
    return bool(_HEX.match(str(color or ""))) and max(contrast(color, INK), contrast(color, WHITE)) >= 4.5


def render_html(doc_type: str, lang: str, rtl: bool, business: dict, person: str, period: str,
                headers: list[str], rows: list[list[str]], gross: float | None, paid: float, due: float,
                formula: str, number: str = "", extras: list | None = None, notes: list | None = None,
                title: str = "", footer: str = "SpeakBook AI", footer_note: str = "", color: str = "",
                layout: str = "classic", logo: str = "", font: str = "sans") -> str:
    L = {k: _l(v, lang) for k, v in LABELS.items()}
    bg, fg = accent(color)
    css = LAYOUTS.get(layout, "").replace("__ACCENT_BG__", bg).replace("__ACCENT_FG__", fg) + FONTS.get(font, "")
    return _tpl.render(
        lang=lang, rtl=rtl, title=title or _l(TITLES.get(doc_type, TITLES["bill"]), lang),
        extras=extras or [], notes=notes or [], shop=business.get("name") or "",
        place=", ".join(x for x in (business.get("city"), business.get("state")) if x), phone=business.get("phone"),
        person=person, person_label=L["name"],
        date_label=L["date"], date=now_ist().strftime("%d %b %Y"), period=period,
        headers=headers, rows=rows, gross=fmt_money(gross) if gross is not None else None,
        paid=fmt_money(paid) if paid else "", due=fmt_money(due), due_positive=due > 0, formula=formula,
        qr=upi_qr_data_uri(business.get("upi_id") or "", business.get("name") or "", due),
        upi=business.get("upi_id"), L=L, number=number, footer=footer, footer_note=footer_note,
        accent_bg=bg, accent_fg=fg, layout_css=css, logo=logo,
    )


def bill_table(lines: list[dict], lang: str) -> tuple[list[str], list[list[str]]]:
    headers = [_l(LABELS[k], lang) for k in ("item", "qty", "rate", "amount")]
    rows = [[l["name"], f"{fmt_num(l['qty'])} {l.get('unit') or ''}".strip(), fmt_money(l["price"]),
             fmt_money(l["amount"])] for l in lines]
    return headers, rows


def sign(doc_id: str) -> str:
    return hmac.new(settings.app_secret.encode(), doc_id.encode(), hashlib.sha256).hexdigest()[:16]


def public_url(doc_id: str) -> str:
    return f"{settings.public_base_url.rstrip('/')}/d/{doc_id}.{sign(doc_id)}"


def verify(token: str) -> str | None:
    doc_id, _, sig = token.partition(".")
    return doc_id if doc_id and hmac.compare_digest(sign(doc_id), sig) else None


def as_file(html: str) -> tuple[bytes, str]:
    """The bytes a bill is stored as: a PDF when WeasyPrint is available, else the HTML page (the app
    converts HTML to PDF itself). Used by the Bill designs preview, so it shows what a bill will be."""
    if _WeasyHTML is not None:
        try:
            return _WeasyHTML(string=html).write_pdf(), "application/pdf"
        except Exception:
            log.warning("pdf render failed; using html", exc_info=True)
    return html.encode("utf-8"), "text/html; charset=utf-8"


async def store(doc_id: str, html: str) -> str:
    """Render and save. Returns the storage path ('local:<file>' or 'supabase:<object>')."""
    data, ext, mime = html.encode("utf-8"), "html", "text/html; charset=utf-8"
    if _WeasyHTML is not None:
        try:
            data, ext, mime = _WeasyHTML(string=html).write_pdf(), "pdf", "application/pdf"
        except Exception:
            log.warning("pdf render failed; storing html", exc_info=True)
    name = f"{doc_id}.{ext}"
    if settings.supabase_url and settings.supabase_service_key:
        url = f"{settings.supabase_url.rstrip('/')}/storage/v1/object/{settings.supabase_storage_bucket}/{name}"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.post(url, content=data, headers={
                    "Authorization": f"Bearer {settings.supabase_service_key}", "apikey": settings.supabase_service_key,
                    "Content-Type": mime, "x-upsert": "true"})
            if r.status_code < 300:
                return f"supabase:{name}"
            log.warning("supabase storage upload -> HTTP %s; storing locally", r.status_code)
        except httpx.HTTPError:
            log.warning("supabase storage unreachable; storing locally")
    folder = Path(settings.storage_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return f"local:{name}"


async def load(storage_path: str) -> tuple[bytes, str]:
    kind, _, name = storage_path.partition(":")
    mime = "application/pdf" if name.endswith(".pdf") else "text/html; charset=utf-8"
    if kind == "supabase":
        url = f"{settings.supabase_url.rstrip('/')}/storage/v1/object/{settings.supabase_storage_bucket}/{name}"
        async with httpx.AsyncClient(timeout=20) as client:
            r = await client.get(url, headers={"Authorization": f"Bearer {settings.supabase_service_key}",
                                               "apikey": settings.supabase_service_key})
        r.raise_for_status()
        return r.content, mime
    return (Path(settings.storage_dir) / name).read_bytes(), mime


async def remove(storage_paths: list[str]) -> int:
    """Delete stored files (business deletion, gap G6). Best effort: a file that is already
    gone is not an error. Returns how many were removed. Only bare file names are accepted,
    so a stored path can never reach outside STORAGE_DIR."""
    local, remote = [], []
    for sp in storage_paths:
        kind, _, name = (sp or "").partition(":")
        if not name or Path(name).name != name:
            continue
        (remote if kind == "supabase" else local if kind == "local" else []).append(name)
    removed = 0
    folder = Path(settings.storage_dir)
    for name in local:
        try:
            (folder / name).unlink()
            removed += 1
        except FileNotFoundError:
            pass
        except OSError:
            log.warning("could not delete a local document file")
    if remote and settings.supabase_url and settings.supabase_service_key:
        url = f"{settings.supabase_url.rstrip('/')}/storage/v1/object/{settings.supabase_storage_bucket}"
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                r = await client.request("DELETE", url, json={"prefixes": remote}, headers={
                    "Authorization": f"Bearer {settings.supabase_service_key}", "apikey": settings.supabase_service_key})
            if r.status_code < 300:
                removed += len(remote)
            else:
                log.warning("supabase storage delete -> HTTP %s", r.status_code)
        except httpx.HTTPError:
            log.warning("supabase storage unreachable; document files not deleted")
    return removed


async def store_bytes(name: str, data: bytes, mime: str) -> str:
    """Save an uploaded file (bill photo, screenshot, PDF). Same places as documents:
    Supabase Storage when configured, else STORAGE_DIR. Returns 'local:<name>' / 'supabase:<name>'."""
    if Path(name).name != name:
        raise ValueError("bad file name")
    if settings.supabase_url and settings.supabase_service_key:
        url = f"{settings.supabase_url.rstrip('/')}/storage/v1/object/{settings.supabase_storage_bucket}/{name}"
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                r = await client.post(url, content=data, headers={
                    "Authorization": f"Bearer {settings.supabase_service_key}", "apikey": settings.supabase_service_key,
                    "Content-Type": mime, "x-upsert": "true"})
            if r.status_code < 300:
                return f"supabase:{name}"
            log.warning("supabase storage upload -> HTTP %s; storing locally", r.status_code)
        except httpx.HTTPError:
            log.warning("supabase storage unreachable; storing locally")
    folder = Path(settings.storage_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_bytes(data)
    return f"local:{name}"


async def load_raw(storage_path: str) -> bytes:
    data, _ = await load(storage_path)
    return data
