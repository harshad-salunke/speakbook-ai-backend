"""Spoken and on-screen reply templates. Short, numbers first, no greetings (PRD speaking
style). Hindi, Marathi and English are built in; any other primary language is produced by
`localize()` (Gemini translation of the Hindi/English line, cached) and falls back to English
when no AI key is set.

`hi_latn` / `mr_latn` are WhatsApp-style romanized lines for messages typed to customers.
"""

from string import Formatter

M: dict[str, dict[str, str]] = {
    "confirm_q": {"hi": "सही है?", "mr": "बरोबर आहे का?", "en": "Is this right?"},
    "saved": {"hi": "सेव हो गया", "mr": "नोंद झाली", "en": "Saved"},
    "cancelled": {"hi": "रद्द किया", "mr": "रद्द केले", "en": "Cancelled"},
    "undone": {"hi": "पिछली एंट्री हटा दी", "mr": "मागची नोंद काढली", "en": "Removed the last entry"},
    "milk_out_not_collection": {"hi": "{name} को दिया दूध, लिया हुआ दूध नहीं लिखा जाएगा। बिक्री ऐसे बोलिए: 'दूध बिक्री 80'",
                                "mr": "{name} ला दिलेले दूध घेतलेले दूध म्हणून लिहिणार नाही. विक्री अशी सांगा: 'दूध विक्री 80'",
                                "en": "Milk given to {name} is not recorded as collected milk. Say a sale like 'milk sale 80'"},
    "corrected": {"hi": "{old} की जगह {new} कर दिया", "mr": "{old} ऐवजी {new} केले", "en": "Changed {old} to {new}"},
    "cannot_correct": {"hi": "पिछली एंट्री में {old} नहीं मिला", "mr": "मागच्या नोंदीत {old} सापडले नाही",
                       "en": "I could not find {old} in the last entry"},
    "nothing_to_undo": {"hi": "हटाने को कुछ नहीं है", "mr": "काढण्यासाठी काही नाही", "en": "Nothing to undo"},
    "say_again": {"hi": "फिर से बोलिए", "mr": "पुन्हा बोला", "en": "Please say that again"},
    "written": {"hi": "लिख दिया", "mr": "लिहिले", "en": "Typed it"},
    "ai_off": {"hi": "AI key not set", "mr": "AI key not set", "en": "AI key not set"},
    "offline": {"hi": "इंटरनेट आने पर करूँगा", "mr": "इंटरनेट आल्यावर करेन", "en": "I'll do it when the internet is back"},
    "not_understood": {"hi": "समझ नहीं आया, फिर से बोलिए", "mr": "समजले नाही, पुन्हा बोला",
                       "en": "Didn't understand — please say it again"},
    "balance": {"hi": "{name} का {amount} बाकी है ({working}).", "mr": "{name} कडे {amount} बाकी आहेत ({working}).",
                "en": "{name} owes {amount} ({working})."},
    "balance_payable": {"hi": "{name} को {amount} देना है ({working}).",
                        "mr": "{name} ला {amount} द्यायचे आहेत ({working}).",
                        "en": "You owe {name} {amount} ({working})."},
    "balance_zero": {"hi": "{name} का कोई बाकी नहीं है.", "mr": "{name} कडे काही बाकी नाही.",
                     "en": "{name} has nothing pending."},
    "ai_busy": {"hi": "अभी AI से जुड़ नहीं पाया, एक बार फिर बोलिए.", "mr": "आत्ता AI शी जोडता आलं नाही, पुन्हा एकदा बोला.",
                "en": "I couldn't reach the AI just now. Please say it again."},
    "small_talk": {"hi": "मैं यहीं हूँ। हिसाब लिखवाइए, किसी का बाकी पूछिए, या स्क्रीन का कोई मैसेज समझाने को कहिए।",
                   "mr": "मी इथे आहे. हिशोब लिहा, कोणाचं बाकी विचारा, किंवा स्क्रीनवरचा मेसेज समजावून घ्या.",
                   "en": "I'm here. Tell me an entry, ask someone's balance, or ask me to explain a message on screen."},
    "unknown_person": {"hi": "{name} नाम का कोई हिसाब नहीं मिला.", "mr": "{name} नावाचा हिशोब मिळाला नाही.",
                       "en": "No account found for {name}."},
    "pending_list": {"hi": "{count} लोगों से {total} लेना है: {list}.",
                     "mr": "{count} लोकांकडून {total} घ्यायचे आहेत: {list}.",
                     "en": "{count} people owe {total}: {list}."},
    "payable_list": {"hi": "{count} लोगों को {total} देना है: {list}.",
                     "mr": "{count} लोकांना {total} द्यायचे आहेत: {list}.",
                     "en": "You owe {count} people {total}: {list}."},
    "none_pending": {"hi": "किसी का कुछ बाकी नहीं है.", "mr": "कोणाचेही काही बाकी नाही.", "en": "Nobody owes anything."},
    "totals": {"hi": "{period} {register}: {value}.", "mr": "{period} {register}: {value}.",
               "en": "{register} {period}: {value}."},
    "attendance_total": {"hi": "{period} {value} {noun}-दिन.", "mr": "{period} {value} {noun}-दिवस.",
                         "en": "{value} {noun}-days {period}."},
    "absent_days": {"hi": "{period} {value} दिन.", "mr": "{period} {value} दिवस.", "en": "{value} days {period}."},
    "day_summary": {"hi": "{period}: {parts}.", "mr": "{period}: {parts}.", "en": "{period}: {parts}."},
    "nothing_logged": {"hi": "{period} कुछ नहीं लिखा गया.", "mr": "{period} काही नोंद नाही.",
                       "en": "Nothing logged {period}."},
    "ask_register": {"hi": "{options}?", "mr": "{options}?", "en": "{options}?"},
    "ask_person": {"hi": "किसका? {options}", "mr": "कोणाचे? {options}", "en": "Whose? {options}"},
    "ask_person_noun": {"hi": "किस {noun} का? {options}", "mr": "कोणत्या {noun}चे? {options}",
                        "en": "Which {noun}? {options}"},
    "ask_amount": {"hi": "कितने रुपये?", "mr": "किती रुपये?", "en": "How much?"},
    "ask_rate_type": {"hi": "घंटे का रेट या दिन का?", "mr": "तासाचा दर की दिवसाचा?", "en": "Hourly rate or daily?"},
    "ask_rate": {"hi": "{item} का रेट कितना?", "mr": "{item} चा दर किती?", "en": "What's the rate for {item}?"},
    "bill_total_paid_q": {"hi": "कुल {amount}. उधार या पैसे मिले?", "mr": "एकूण {amount}. उधारी की पैसे मिळाले?",
                          "en": "Total {amount}. On credit or paid?"},
    "make_pdf_q": {"hi": "{working} = {amount}. PDF बनाऊँ?", "mr": "{working} = {amount}. PDF बनवू का?",
                   "en": "{working} = {amount}. Make the PDF?"},
    "bill_ready": {"hi": "बिल तैयार: {amount}", "mr": "बिल तयार: {amount}", "en": "Bill ready: {amount}"},
    # A customer's bill with no payment said: booked on their account (pending), nothing asked.
    "bill_on_credit": {"hi": "{name} का बिल तैयार: {amount}। {due} उधार में लिखा।",
                       "mr": "{name} चे बिल तयार: {amount}. {due} उधारीत लिहिले.",
                       "en": "{name}'s bill is ready: {amount}. {due} added to their account."},
    "statement_ready": {"hi": "{name} का हिसाब तैयार: {amount}", "mr": "{name} चा हिशोब तयार: {amount}",
                        "en": "{name}'s statement ready: {amount}"},
    "negative_amount": {"hi": "रकम माइनस में नहीं लिख सकते. बताइए: उधार दिया या पैसे मिले?",
                        "mr": "रक्कम उणे लिहू शकत नाही. सांगा: उधार दिले की पैसे मिळाले?",
                        "en": "I can't save a negative amount. Did you give credit or receive money?"},
    "invalid_value": {"hi": "{field} {value} सही नहीं लगता. फिर से बताइए?",
                      "mr": "{field} {value} बरोबर वाटत नाही. पुन्हा सांगा?",
                      "en": "{field} {value} doesn't look right. Say it again?"},
    "need_chat": {"hi": "किसका? चैट खोलकर बोलिए या नाम बताइए.", "mr": "कोणाचे? चॅट उघडा किंवा नाव सांगा.",
                  "en": "Whose? Open their chat or say the name."},
    "no_text": {"hi": "कोई मैसेज नहीं मिला. टेक्स्ट चुनें या कॉपी करें.", "mr": "मेसेज मिळाला नाही. मजकूर निवडा किंवा कॉपी करा.",
                "en": "No message found. Select or copy the text first."},
    "low_stock": {"hi": "{items} खत्म होने वाला है", "mr": "{items} संपत आले आहे", "en": "{items} running low"},
    # ReAct order check: every number comes from the message or the stock register.
    "order_from": {"hi": "{name} ने ऑर्डर भेजा है: {items}।", "mr": "{name} यांनी ऑर्डर पाठवली आहे: {items}.",
                   "en": "{name} has sent an order: {items}."},
    "order_none": {"hi": "मैसेज में स्टॉक का कोई सामान नहीं मिला।", "mr": "मेसेजमध्ये स्टॉकमधला कोणताही माल सापडला नाही.",
                   "en": "I couldn't find any stock item in this message."},
    "stock_enough": {"hi": "{item}: {have} है, {want} चाहिए, हो जाएगा", "mr": "{item}: {have} आहे, {want} हवे, होईल",
                     "en": "{item}: {have} in stock, {want} asked, enough"},
    "stock_short": {"hi": "{item}: सिर्फ़ {have} है, {want} चाहिए", "mr": "{item}: फक्त {have} आहे, {want} हवे",
                    "en": "{item}: only {have} in stock, {want} asked"},
    "stock_out": {"hi": "{item} खत्म है", "mr": "{item} संपले आहे", "en": "{item} is out of stock"},
    "stock_have": {"hi": "{item}: {have} है", "mr": "{item}: {have} आहे", "en": "{item}: {have} in stock"},
    "stock_unit": {"hi": "{item}: {have} है, {want} चाहिए, इकाई अलग है, देख लीजिए",
                   "mr": "{item}: {have} आहे, {want} हवे, एकक वेगळे आहे, तपासा",
                   "en": "{item}: {have} in stock, {want} asked in a different unit, please check"},
    "stock_unknown": {"hi": "{item} का स्टॉक लिखा नहीं है", "mr": "{item} चा स्टॉक नोंदवलेला नाही",
                      "en": "{item}: no stock recorded"},
    "stock_left": {"hi": "{item} {qty} बचा है", "mr": "{item} {qty} शिल्लक", "en": "{item}: {qty} left"},
    "profile_added": {"hi": "नया रजिस्टर बना दिया: {name}", "mr": "नवीन रजिस्टर बनवले: {name}",
                      "en": "New register added: {name}"},
    "profile_removed": {"hi": "{name} रजिस्टर हटा दिया", "mr": "{name} रजिस्टर काढले", "en": "Removed register {name}"},
    "profile_remove_q": {"hi": "{name} रजिस्टर हटा दूँ? इसकी {count} एंट्री छिप जाएँगी। नाम फिर से जोड़ने पर वापस आ जाएँगी।",
                         "mr": "{name} रजिस्टर काढू का? त्यातील {count} नोंदी लपतील. पुन्हा जोडल्यास परत येतील.",
                         "en": "Remove register {name}? Its {count} entries will be hidden. Add it again to bring them back."},
    "profile_restored": {"hi": "{name} रजिस्टर वापस आ गया, {count} एंट्री के साथ", "mr": "{name} रजिस्टर परत आले, {count} नोंदींसह",
                         "en": "Register {name} is back, with {count} entries"},
    "profile_exists": {"hi": "{name} रजिस्टर पहले से है", "mr": "{name} रजिस्टर आधीच आहे", "en": "Register {name} already exists"},
    "rate_saved": {"hi": "रेट सेव: {amount}", "mr": "दर जतन: {amount}", "en": "Rate saved: {amount}"},
    "log_order_q": {"hi": "ये ऑर्डर रजिस्टर में लिख दूँ?", "mr": "ही ऑर्डर रजिस्टरमध्ये लिहू का?",
                    "en": "Shall I log this order?"},
    "salary": {"hi": "{name}: {working} = {amount}", "mr": "{name}: {working} = {amount}", "en": "{name}: {working} = {amount}"},
    "deliveries_today": {"hi": "आज {count} डिलीवरी हैं: {list}", "mr": "आज {count} डिलिव्हरी आहेत: {list}",
                         "en": "{count} deliveries today: {list}"},
    "best_sellers": {"hi": "पिछले 30 दिन में सबसे ज़्यादा बिका: {list}", "mr": "मागील 30 दिवसांत सर्वात जास्त विकले: {list}",
                     "en": "Best sellers in the last 30 days: {list}"},
    "best_sellers_none": {"hi": "पिछले 30 दिन में अभी कोई बिक्री दर्ज नहीं है", "mr": "मागील 30 दिवसांत अजून विक्री नोंदलेली नाही",
                          "en": "No sales recorded in the last 30 days yet"},
    "deliveries_tomorrow": {"hi": "कल {count} डिलीवरी हैं: {list}", "mr": "उद्या {count} डिलिव्हरी आहेत: {list}",
                            "en": "{count} deliveries tomorrow: {list}"},
    "deliveries_on": {"hi": "{day} को {count} डिलीवरी हैं: {list}", "mr": "{day} रोजी {count} डिलिव्हरी आहेत: {list}",
                      "en": "{count} deliveries on {day}: {list}"},
    "pending_orders": {"hi": "{count} ऑर्डर बाकी: {list}", "mr": "{count} ऑर्डर बाकी: {list}",
                       "en": "{count} orders pending: {list}"},
    "receivable_brief": {"hi": "आज {count} लोगों से {total} लेना है", "mr": "आज {count} लोकांकडून {total} घ्यायचे आहेत",
                         "en": "{count} people owe {total}"},
    "labour_brief": {"hi": "कल {count} मजदूर आए", "mr": "काल {count} मजूर आले", "en": "{count} workers came yesterday"},
    "milk_brief": {"hi": "कल {litres} लीटर दूध आया", "mr": "काल {litres} लिटर दूध आले", "en": "{litres} litres collected yesterday"},
    "briefing_empty": {"hi": "आज के लिए कुछ खास नहीं.", "mr": "आजसाठी विशेष काही नाही.", "en": "Nothing special for today."},
    # Typed to customers: romanized like a real WhatsApp message.
    "reply_balance": {"hi": "{greeting} {name} ji, aapka {amount} baaki hai 🙏",
                      "hi_latn": "{greeting} {name} ji, aapka {amount} baaki hai 🙏",
                      "mr": "{greeting} {name}, tumche {amount} baaki aahet 🙏",
                      "mr_latn": "{greeting} {name}, tumche {amount} baaki aahet 🙏",
                      "en": "Hello {name}, your pending balance is {amount}. 🙏"},
    "reply_reminder": {"hi": "{greeting} {name} ji, aapka {amount} baaki hai. Kripya jaldi bhej dijiye 🙏",
                       "mr": "{greeting} {name}, tumche {amount} baaki aahet. Krupaya lavkar pathva 🙏",
                       "en": "Hello {name}, a gentle reminder that {amount} is pending. Kindly pay at the earliest. 🙏"},
    "reply_ready": {"hi": "{greeting} {name} ji, aapka {item} taiyaar hai. Aakar le jaiye 🙏",
                    "mr": "{greeting} {name}, tumcha {item} tayar aahe. Gheun ja 🙏",
                    "en": "Hello {name}, your {item} is ready for pickup. 🙏"},
    "reply_delivery": {"hi": "{greeting} {name} ji, aapka {item} {due} tak taiyaar ho jayega 🙏",
                       "mr": "{greeting} {name}, tumcha {item} {due} paryant tayar hoil 🙏",
                       "en": "Hello {name}, your {item} will be ready by {due}. 🙏"},
    "reply_rate": {"hi": "Sabhi kisan bhaiyon ko soochna: aaj se doodh ka rate {amount} prati litre hai 🙏",
                   "mr": "Sarva shetkari bandhunna suchana: aajpasun dudhacha dar {amount} prati litre aahe 🙏",
                   "en": "Notice to all farmers: the milk rate from today is {amount} per litre. 🙏"},
    "reply_bill": {"hi": "{greeting} {name} ji, aapka bill {amount} ka hai: {link}",
                   "mr": "{greeting} {name}, tumche bill {amount} che aahe: {link}",
                   "en": "Hello {name}, here is your bill for {amount}: {link}"},
}

PERIOD_LABELS = {
    "today": {"hi": "आज", "mr": "आज", "en": "today"},
    "yesterday": {"hi": "कल", "mr": "काल", "en": "yesterday"},
    "week": {"hi": "इस हफ्ते", "mr": "या आठवड्यात", "en": "this week"},
    "month": {"hi": "इस महीने", "mr": "या महिन्यात", "en": "this month"},
    "all": {"hi": "अब तक", "mr": "आतापर्यंत", "en": "so far"},
}

OR_WORD = {"hi": "या", "mr": "किंवा", "en": "or"}
NEW_WORD = {"hi": "नया", "mr": "नवीन", "en": "new"}
ALL_WORD = {"hi": "सबका", "mr": "सगळ्यांचे", "en": "everyone"}

_BUILTIN = ("hi", "mr", "en")


def base_lang(lang: str) -> str:
    """Language whose built-in template is used before translation."""
    lang = lang.split("_")[0]  # "hi_latn" → "hi"
    if lang in _BUILTIN:
        return lang
    if lang in ("mai", "doi", "brx", "sa", "ne", "kok"):
        return "hi"
    return "en"


def say(key: str, lang: str, **kw) -> str:
    tpl = M[key]
    text = tpl.get(lang) or tpl.get(base_lang(lang)) or tpl["en"]
    safe = {k: v for k, v in kw.items()}
    for _, field, _, _ in Formatter().parse(text):
        if field and field not in safe:
            safe[field] = ""
    from app.services.numbers import singular_one
    return singular_one(text.format(**safe).replace("  ", " ").strip())


def period_label(period: str, lang: str) -> str:
    d = PERIOD_LABELS.get(period, PERIOD_LABELS["all"])
    return d.get(lang) or d.get(base_lang(lang)) or d["en"]


def join_options(options: list[str], lang: str) -> str:
    if not options:
        return ""
    if len(options) == 1:
        return options[0]
    word = OR_WORD.get(base_lang(lang), "or")
    return ", ".join(options[:-1]) + f" {word} " + options[-1]


def word(d: dict, lang: str) -> str:
    return d.get(lang) or d.get(base_lang(lang)) or d["en"]
