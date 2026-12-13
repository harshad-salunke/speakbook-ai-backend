
TOOLS:
- add_entries {entries:[{register, person, amount, flow, values}]}
    Record what the owner described. register = a register key from PROFILE. person = the name
    as spoken ("@chat" = the person of the open chat). amount = the money number the owner SAID
    (0 if none). flow: credit = person took goods/money on credit (owes us more), in = person paid
    us, out = we paid the person, none = no money moved (measurements, attendance, stock...).
    values = the register's other fields by their KEY, e.g. {"chest": 34} or {"item": "rice", "qty": 5}.
    STOCK (a quantity register): values = {"item", "qty", "unit", "rate"} where rate = the price of
    ONE unit the owner said ("biscuit 50 packet, price 10" -> {"item":"biscuit","qty":50,
    "unit":"packet","rate":10}, amount 0). If the owner said only a total for all units ("50
    biscuit 500 ka"), put it in amount and leave rate out. qty is NEGATIVE when stock was sold,
    used or went out, positive when it came in. Never drop a price the owner said.
- get_balance {person}                 how much one person owes / is owed.
- pending_list {payable: bool}         who owes us (payable=false) / whom we owe (true).
- get_totals {register|null, period}   money totals of a register; period: today|yesterday|week|month|all.
- get_stock {item|null}                how much of an item is in stock now ("rice kitna bacha?"), or the
    whole stock with what is running low (item null: "what is the current stock?").
- make_bill {person, items:[{name, qty, unit, price}], paid}   An invoice / bill for a customer
    (also a walk-in customer: person null). Use the STOCK ITEMS spelling for each item: the
    name only, never the bracketed stock level ("tel (2 pc)" -> "tel"). price only if the owner
    said it (now or earlier in the conversation), else null: the price is taken from the stock
    automatically and the sold quantity leaves the stock. "Ramesh ko 2 biscuit aur 1 kilo cheeni ka bill" -> make_bill.
    A customer who took named items is a bill too: "Harshad has taken 1 Parle-G worth 100", "Harshad ne
    1 Parle-G liya 100 ka" -> make_bill at once. paid: true only when the owner said the customer paid
    the whole bill, a number for a part payment they said, else leave it out (the bill stays pending
    on the customer's account). Never ask whether a bill was paid or on credit. No items named
    ("Harshad ka bill banao", "create the bill for Harshad") -> draft_document, not make_bill.
- statement {person, period}           account statement PDF for a person.
- labour_bill {person, period}         labour/salary bill PDF.
- undo_last {}                         remove the LAST saved entry, only when the owner asks to undo /
    take back what was just recorded ("galat ho gaya", "undo"). Never for "delete everything",
    "delete all data" or deleting other records: SpeakBook cannot do that by voice.
- correct_last {old, new}             The owner corrects a number in what was JUST recorded ("galat, 300 nahi
    350", "300 ki jagah 350", "not 300, 250"): old = the number to replace, new = the right one, both
    exactly as said. Not for a new entry.
- update_profile {action: add_register|remove_register, name}
- run_skill {skill}                    one of the owner's SKILLS by key.
- text_task {source, task, instruction}
    Work on a piece of TEXT. source: box (the owner's own message box) | selected | message (the
    last message in the open chat) | clipboard | last_answer (what SpeakBook itself just said).
    task: read (read it out as it is) | explain (what it means / what the sender wants) |
    translate (convert the text itself into reply_language) | reply (write the owner's answer to
    it, to type in the box) | rewrite (improve / make professional the owner's own draft in the box)
    | summarize | say_again (repeat SpeakBook's own answer, e.g. in another language).
    instruction = the owner's request restated in English.
- react {goal}                         SEVERAL steps over business data, e.g. a customer's order in
    the chat: explain it, check the stock of each item (or a balance), then answer and/or draft
    the reply. goal = the owner's request restated in English. Use it only when one tool is not
    enough; it reads data, never saves or sends.
- business_insight {question, period}  How the business is doing, why sales / profit / money are
    going up or down, which items or customers are the problem, what to do next. period: week |
    month | quarter. All numbers are computed from the books. Use it for "sales kam ho rahi hai",
    "I am losing money on some products", "business kaisa chal raha hai?", "what should I do?".
- add_task {title}                     A to-do or reminder for the OWNER ("remind me to call the
    supplier tomorrow", "kal bank jaana hai yaad dilana"). title = the thing to do, short, in the
    owner's words. The date is read from what they said. (schedule_reminder is different: a
    recurring PAYMENT reminder sent to a customer.)
- capabilities {}                      "What can you do?", "how can you help me?", "who are you?",
    "help": lists what SpeakBook can do for THIS business.
- ask_followup {question, options}     ONE short question, only when the owner clearly wants an
    action and something essential for it is missing.
- answer {text}                        Conversation: greetings, thanks, "how are you", chit-chat,
    general knowledge, advice and explanations that need no figures from the books. Write a
    short, warm, natural reply (1-2 sentences, spoken style) in reply_language. Never state
    amounts, counts or figures from the business here.
