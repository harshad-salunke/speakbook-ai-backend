"""Bill / statement / labour-bill PDF words in the main languages beyond hi / mr / en (owner decision
2026-12-11: PDFs in 7 main Indian languages; the app itself keeps all 23).

PDF_LANGS: languages a PDF is printed in. Any other language prints its base language's words
(messages.base_lang: Hindi for Hindi-belt languages, else English), as before.
Keys follow documents.TITLES / documents.LABELS / docflow.W / docflow.PERIOD_WORDS.
Draft wording (2026-12-11): to be checked by a native speaker, like the language packs.
"""

PDF_LANGS = ("hi", "mr", "bn", "ta", "te", "gu", "kn", "en")

WORDS: dict[str, dict[str, str]] = {
    "bn": {
        # statement / labour-bill columns
        "h.date": "তারিখ", "h.litres": "লিটার", "h.fat": "ফ্যাট", "h.amount": "টাকা", "h.details": "বিবরণ", "h.balance": "ব্যালেন্স", "h.days": "দিন", "h.rate": "দর", "h.full_days": "পুরো দিন", "h.half_days": "অর্ধেক দিন",
        # titles
        "t.bill": "বিল", "t.slip": "অর্ডার স্লিপ", "t.statement": "হিসাব", "t.labour_bill": "মজুরি বিল",
        "t.sale_bill": "বিল", "t.buyer_bill": "দুধের বিল", "t.tailor_bill": "সেলাই বিল", "t.order_slip": "অর্ডার স্লিপ",
        "t.quotation": "কোটেশন", "t.client_bill": "রানিং বিল", "t.farmer_statement": "কৃষকের হিসাব",
        "t.monthly_report": "মাসিক রিপোর্ট",
        # table and totals
        "l.item": "জিনিস", "l.qty": "পরিমাণ", "l.rate": "দর", "l.amount": "টাকা", "l.total": "মোট", "l.paid": "জমা",
        "l.due": "বাকি", "l.date": "তারিখ", "l.pay_upi": "UPI-তে টাকা দিন", "l.name": "নাম",
        # bill lines and labour bill
        "w.discount": "ছাড়", "w.charge": "চার্জ", "w.previous_billed": "আগের বিল", "w.retention": "রিটেনশন (আটকে রাখা টাকা)",
        "w.advance": "অগ্রিম", "w.net": "ছাড়ের পরে", "w.delivery": "ডেলিভারি", "w.measure": "মাপ", "w.site": "সাইট",
        "w.valid": "এই কোটেশন 15 দিনের জন্য বৈধ", "w.items": "জিনিস", "w.goods": "মাল", "w.worker": "শ্রমিক",
        "w.days": "দিন", "w.half": "অর্ধেক দিন", "w.wage": "মজুরি", "w.carry": "বাকি অগ্রিম (পরের বিলে)", "w.pay": "দিতে হবে",
        # periods
        "p.today": "আজ", "p.yesterday": "গতকাল", "p.week": "এই সপ্তাহে", "p.month": "এই মাসে", "p.all": "এখন পর্যন্ত",
    },
    "ta": {
        # statement / labour-bill columns
        "h.date": "தேதி", "h.litres": "லிட்டர்", "h.fat": "கொழுப்பு", "h.amount": "தொகை", "h.details": "விவரம்", "h.balance": "இருப்பு", "h.days": "நாட்கள்", "h.rate": "விலை", "h.full_days": "முழு நாட்கள்", "h.half_days": "அரை நாட்கள்",
        "t.bill": "பில்", "t.slip": "ஆர்டர் சீட்டு", "t.statement": "கணக்கு", "t.labour_bill": "கூலி பில்",
        "t.sale_bill": "பில்", "t.buyer_bill": "பால் பில்", "t.tailor_bill": "தையல் பில்", "t.order_slip": "ஆர்டர் சீட்டு",
        "t.quotation": "விலைப்புள்ளி", "t.client_bill": "ரன்னிங் பில்", "t.farmer_statement": "விவசாயி கணக்கு",
        "t.monthly_report": "மாத அறிக்கை",
        "l.item": "பொருள்", "l.qty": "அளவு", "l.rate": "விலை", "l.amount": "தொகை", "l.total": "மொத்தம்",
        "l.paid": "செலுத்தியது", "l.due": "நிலுவை", "l.date": "தேதி", "l.pay_upi": "UPI மூலம் செலுத்தவும்", "l.name": "பெயர்",
        "w.discount": "தள்ளுபடி", "w.charge": "கட்டணம்", "w.previous_billed": "முந்தைய பில்கள்",
        "w.retention": "தக்கவைப்புத் தொகை", "w.advance": "முன்பணம்", "w.net": "தள்ளுபடிக்குப் பின்", "w.delivery": "டெலிவரி",
        "w.measure": "அளவுகள்", "w.site": "சைட்", "w.valid": "இந்த விலைப்புள்ளி 15 நாட்களுக்கு செல்லும்",
        "w.items": "பொருட்கள்", "w.goods": "பொருட்கள்", "w.worker": "தொழிலாளி", "w.days": "நாட்கள்",
        "w.half": "அரை நாட்கள்", "w.wage": "கூலி", "w.carry": "மீதி முன்பணம் (அடுத்த பில்லில்)", "w.pay": "கொடுக்க வேண்டியது",
        "p.today": "இன்று", "p.yesterday": "நேற்று", "p.week": "இந்த வாரம்", "p.month": "இந்த மாதம்", "p.all": "இதுவரை",
    },
    "te": {
        # statement / labour-bill columns
        "h.date": "తేదీ", "h.litres": "లీటర్లు", "h.fat": "కొవ్వు", "h.amount": "విలువ", "h.details": "వివరాలు", "h.balance": "బ్యాలెన్స్", "h.days": "రోజులు", "h.rate": "ధర", "h.full_days": "పూర్తి రోజులు", "h.half_days": "సగం రోజులు",
        "t.bill": "బిల్లు", "t.slip": "ఆర్డర్ చీటీ", "t.statement": "లెక్క", "t.labour_bill": "కూలీ బిల్లు",
        "t.sale_bill": "బిల్లు", "t.buyer_bill": "పాల బిల్లు", "t.tailor_bill": "కుట్టు బిల్లు", "t.order_slip": "ఆర్డర్ చీటీ",
        "t.quotation": "కొటేషన్", "t.client_bill": "రన్నింగ్ బిల్లు", "t.farmer_statement": "రైతు లెక్క",
        "t.monthly_report": "నెలవారీ నివేదిక",
        "l.item": "వస్తువు", "l.qty": "పరిమాణం", "l.rate": "ధర", "l.amount": "విలువ", "l.total": "మొత్తం",
        "l.paid": "చెల్లించింది", "l.due": "బాకీ", "l.date": "తేదీ", "l.pay_upi": "UPI ద్వారా చెల్లించండి", "l.name": "పేరు",
        "w.discount": "తగ్గింపు", "w.charge": "ఛార్జ్", "w.previous_billed": "గత బిల్లులు", "w.retention": "నిలిపి ఉంచిన మొత్తం",
        "w.advance": "అడ్వాన్స్", "w.net": "తగ్గింపు తర్వాత", "w.delivery": "డెలివరీ", "w.measure": "కొలతలు", "w.site": "సైట్",
        "w.valid": "ఈ కొటేషన్ 15 రోజులు చెల్లుతుంది", "w.items": "వస్తువులు", "w.goods": "సరుకులు", "w.worker": "కూలీ",
        "w.days": "రోజులు", "w.half": "సగం రోజులు", "w.wage": "కూలి", "w.carry": "మిగిలిన అడ్వాన్స్ (తదుపరి బిల్లులో)", "w.pay": "చెల్లించాల్సింది",
        "p.today": "ఈరోజు", "p.yesterday": "నిన్న", "p.week": "ఈ వారం", "p.month": "ఈ నెల", "p.all": "ఇప్పటివరకు",
    },
    "gu": {
        # statement / labour-bill columns
        "h.date": "તારીખ", "h.litres": "લિટર", "h.fat": "ફેટ", "h.amount": "રકમ", "h.details": "વિગત", "h.balance": "બાકી", "h.days": "દિવસ", "h.rate": "ભાવ", "h.full_days": "પૂરા દિવસ", "h.half_days": "અડધા દિવસ",
        "t.bill": "બિલ", "t.slip": "ઓર્ડર સ્લિપ", "t.statement": "હિસાબ", "t.labour_bill": "મજૂરી બિલ",
        "t.sale_bill": "બિલ", "t.buyer_bill": "દૂધ બિલ", "t.tailor_bill": "સિલાઈ બિલ", "t.order_slip": "ઓર્ડર સ્લિપ",
        "t.quotation": "કોટેશન", "t.client_bill": "રનિંગ બિલ", "t.farmer_statement": "ખેડૂત હિસાબ",
        "t.monthly_report": "માસિક અહેવાલ",
        "l.item": "વસ્તુ", "l.qty": "જથ્થો", "l.rate": "ભાવ", "l.amount": "રકમ", "l.total": "કુલ", "l.paid": "જમા",
        "l.due": "બાકી", "l.date": "તારીખ", "l.pay_upi": "UPI થી ચૂકવો", "l.name": "નામ",
        "w.discount": "છૂટ", "w.charge": "ચાર્જ", "w.previous_billed": "અગાઉના બિલ", "w.retention": "રીટેન્શન (રોકેલી રકમ)",
        "w.advance": "એડવાન્સ", "w.net": "છૂટ પછી", "w.delivery": "ડિલિવરી", "w.measure": "માપ", "w.site": "સાઇટ",
        "w.valid": "આ કોટેશન 15 દિવસ માટે માન્ય છે", "w.items": "વસ્તુઓ", "w.goods": "માલ", "w.worker": "મજૂર",
        "w.days": "દિવસ", "w.half": "અડધા દિવસ", "w.wage": "મજૂરી", "w.carry": "બાકી એડવાન્સ (આગામી બિલમાં)", "w.pay": "ચૂકવવાના",
        "p.today": "આજે", "p.yesterday": "ગઈકાલે", "p.week": "આ અઠવાડિયે", "p.month": "આ મહિને", "p.all": "અત્યાર સુધી",
    },
    "kn": {
        # statement / labour-bill columns
        "h.date": "ದಿನಾಂಕ", "h.litres": "ಲೀಟರ್", "h.fat": "ಕೊಬ್ಬು", "h.amount": "ಮೊತ್ತ", "h.details": "ವಿವರ", "h.balance": "ಬಾಕಿ", "h.days": "ದಿನಗಳು", "h.rate": "ದರ", "h.full_days": "ಪೂರ್ಣ ದಿನಗಳು", "h.half_days": "ಅರ್ಧ ದಿನಗಳು",
        "t.bill": "ಬಿಲ್", "t.slip": "ಆರ್ಡರ್ ಚೀಟಿ", "t.statement": "ಲೆಕ್ಕ", "t.labour_bill": "ಕೂಲಿ ಬಿಲ್",
        "t.sale_bill": "ಬಿಲ್", "t.buyer_bill": "ಹಾಲಿನ ಬಿಲ್", "t.tailor_bill": "ಹೊಲಿಗೆ ಬಿಲ್", "t.order_slip": "ಆರ್ಡರ್ ಚೀಟಿ",
        "t.quotation": "ಕೊಟೇಶನ್", "t.client_bill": "ರನ್ನಿಂಗ್ ಬಿಲ್", "t.farmer_statement": "ರೈತರ ಲೆಕ್ಕ",
        "t.monthly_report": "ಮಾಸಿಕ ವರದಿ",
        "l.item": "ವಸ್ತು", "l.qty": "ಪ್ರಮಾಣ", "l.rate": "ದರ", "l.amount": "ಮೊತ್ತ", "l.total": "ಒಟ್ಟು",
        "l.paid": "ಪಾವತಿಸಿದ್ದು", "l.due": "ಬಾಕಿ", "l.date": "ದಿನಾಂಕ", "l.pay_upi": "UPI ಮೂಲಕ ಪಾವತಿಸಿ", "l.name": "ಹೆಸರು",
        "w.discount": "ರಿಯಾಯಿತಿ", "w.charge": "ಶುಲ್ಕ", "w.previous_billed": "ಹಿಂದಿನ ಬಿಲ್‌ಗಳು", "w.retention": "ತಡೆಹಿಡಿದ ಮೊತ್ತ",
        "w.advance": "ಮುಂಗಡ", "w.net": "ರಿಯಾಯಿತಿಯ ನಂತರ", "w.delivery": "ಡೆಲಿವರಿ", "w.measure": "ಅಳತೆ", "w.site": "ಸೈಟ್",
        "w.valid": "ಈ ಕೊಟೇಶನ್ 15 ದಿನಗಳವರೆಗೆ ಮಾನ್ಯ", "w.items": "ವಸ್ತುಗಳು", "w.goods": "ಸರಕು", "w.worker": "ಕಾರ್ಮಿಕ",
        "w.days": "ದಿನಗಳು", "w.half": "ಅರ್ಧ ದಿನಗಳು", "w.wage": "ಕೂಲಿ", "w.carry": "ಬಾಕಿ ಮುಂಗಡ (ಮುಂದಿನ ಬಿಲ್‌ನಲ್ಲಿ)", "w.pay": "ಕೊಡಬೇಕಾದ್ದು",
        "p.today": "ಇಂದು", "p.yesterday": "ನಿನ್ನೆ", "p.week": "ಈ ವಾರ", "p.month": "ಈ ತಿಂಗಳು", "p.all": "ಇಲ್ಲಿಯವರೆಗೆ",
    },
}


def merge(table: dict[str, dict[str, str]], prefix: str) -> None:
    """Add the extra languages to a {key: {lang: text}} table in place (keys present in WORDS only)."""
    for lang, words in WORDS.items():
        for key, d in table.items():
            text = words.get(f"{prefix}.{key}")
            if text and lang not in d:
                d[lang] = text


def pdf_lang(lang: str) -> str:
    """The language a PDF is printed in: one of PDF_LANGS, else the base language (as before)."""
    from app.services.messages import base_lang

    code = (lang or "").split("_")[0].split("-")[0]
    return code if code in PDF_LANGS else base_lang(lang or "en")
