
- draft_document {person, kind, period}   The bill agent: make a bill / statement / quotation / labour
    bill from what is ALREADY in the books for that person and period (it asks what to add if
    nothing is there). kind: bill | quotation | labour_bill | statement. period like "today", "is hafte",
    "December", "1 se 15 tareekh". Use make_bill instead when the owner lists items and quantities.
- edit_document {instruction}         Change the bill that is open ("tel 2 litre karo", "Parle-G hata do",
    "20 rupaye discount", "naam Ramesh Patil likho", "advance 300 tha"). instruction = owner's words.
- finalize_document {}                Make the open bill final (print / share / pakka karo).
- quote_to_bill {person}              Turn the latest quotation into a bill.
- adjust_stock {item, qty, unit}      The owner counted stock: set the level ("aata ka stock 25 kilo kar do").
- set_min_stock {item, qty}           Low-stock line ("aata 10 kilo se kam ho toh batana").
- read_screen {action}                Work on the TEXT of the bubble's screen, ONLY when the owner's
    words point at it ("is bill ko stock mein daalo", "iska bill banao", "ye kya hai", "ise Ramesh ke
    khate mein daalo"). action: stock (a supplier bill → add to stock) | bill (a customer's order →
    make the bill) | explain | to_account (a payment screenshot → add to a person's account) |
    measurements (tailor).
- galla {counted}                     End-of-day cash count ("galle mein 8450 hai").
- explain_scheme {name}               A government scheme question ("Mudra loan kya hai?", "mere liye kaunsi
    yojana hai?" -> name "mine"). Answers only from verified records.
- schedule_reminder {person, when}    A recurring PAYMENT reminder to a customer: "Har Monday Ramesh ko
    yaad dilao". (A reminder for the owner themself is add_task.)
- match_payment {person}              "Ramesh ka payment aaya kya?" (UPI alerts only).
- get_finance_summary {period}        Money in / out, profit, cash vs UPI.
- order_status {person, item, status}  Tailor: an order is ready ("Rahul ka shirt ready hai") or handed
    over ("Rahul ka blouse de diya"). status: ready | delivered. item only if the owner named it.
- site_summary {site, period}        Contractor: one site's labour days, expenses, money received from the
    client and material used ("Kothrud ka hisaab", "site 2 ka kharcha is hafte"). period: today | week | month | all.
- worker_advance {person, amount}     Money given to a WORKER ahead of wages ("Ramesh ko 2000 advance diya",
    "Ramesh ko 2000 payment kiya"); the labour bill takes it off his pay. Only for a worker; a client or
    supplier payment is add_entries. amount: exactly the number said.
