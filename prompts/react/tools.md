
READ-ONLY TOOLS (one per step):
- read_screen {source}       source: message (last message in the open chat) | selected | box
                             (the owner's message box) | clipboard | last_answer. Returns the text.
- check_stock {items:[{name, qty, unit}]}
                             For each item a customer asked for: what is in stock and whether it is
                             enough. qty/unit only if written in the text (else null).
- stock_list {}              Every stock item with its quantity and whether it is low.
- get_balance {person}       How much a person owes us (positive) or we owe them (negative).
- find_person {name}         Saved people whose name matches.
- finish {speak, reply, reply_language}
    speak = what to SAY to the owner, in reply_language: what the text says / wants, and what you
    found (stock, balance). Short, spoken style, no markdown.
    reply = OPTIONAL draft message for the owner to send to the customer (in the customer's
    language and script), or "" if the owner did not ask for a reply. It is never sent by itself.
