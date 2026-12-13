"""Prompt and tool registry for the voice planner (PLAN M7 U3, docs/agent-architecture.md §4).

The planner's system prompt lives in backend/prompts/planner/ (reviewed like code):
    intro.md · tools_core.md · tools_finale.md · rules.md
`planner_system(c)` assembles them in that order and keeps, from the two tool sections, only the
tools this business can use (TOOL_NEEDS: a capability or a module from the resolved config). A
tool with no entry is core (every business). A type preset may keep extra tools with
`planner.extra_tools` (Kirana keeps today's full list, so its prompt is byte-identical, rule 7).

`allowed_tools(c)` is also the dispatch guard: a plan naming a tool outside it is refused.
"""

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from app.services import catalog, profiles
from app.services.turnctx import C

PROMPT_DIR = Path(__file__).resolve().parents[2] / "prompts"
SECTIONS = ("tools_core.md", "tools_finale.md")

# What a tool needs: ("cap", flag) or ("module", key). Tools not listed are core.
TOOL_NEEDS: dict[str, tuple[str, str]] = {
    "get_stock": ("cap", "stock"),
    "adjust_stock": ("cap", "stock"),
    "set_min_stock": ("cap", "stock"),
    "labour_bill": ("cap", "labour_attendance"),
    "quote_to_bill": ("cap", "quotation"),
    "galla": ("module", "sales"),  # the cash drawer belongs to selling at a counter
    "site_summary": ("cap", "sites"),
    "order_status": ("cap", "orders_with_measurements"),
    "worker_advance": ("cap", "labour_attendance"),
}
_TOOL_LINE = re.compile(r"^- ([a-z_]+) [{(]")

# Argument checks before a planned tool runs (U3). A value of the wrong type, or a period / mode the
# tool does not know, is dropped so the tool uses its default; numeric text becomes a number. Tools and
# keys not listed pass through as they are. A rule may also be a function: value -> cleaned value,
# raising ValueError to drop it.
PERIODS = ("today", "yesterday", "week", "month", "all")
_PAID_FULL = {"paid", "full", "cash", "upi", "online", "yes", "true"}
_PAID_NONE = {"credit", "udhaar", "udhar", "unpaid", "pending", "due", "no", "false", "none", "0"}


def bill_payment(v: object) -> float | str | None:
    """make_bill's `paid` as the planner sends it (live logs: true / false / "credit" as well as
    numbers) → a number paid now, "full" (the whole bill was paid) or None (nothing said: the bill
    stays pending on the customer's account). Anything else is dropped."""
    if isinstance(v, bool):
        return "full" if v else None
    if isinstance(v, (int, float)):
        return float(v) if v > 0 else None
    if isinstance(v, str):
        s = v.strip().lower()
        if s in _PAID_FULL:
            return "full"
        if s in _PAID_NONE or not s:
            return None
        return bill_payment(float(s.replace(",", "").replace("₹", "")))
    raise ValueError(v)
ARG_SCHEMA: dict[str, dict[str, object]] = {
    "get_totals": {"period": PERIODS, "register": str},
    "statement": {"period": PERIODS, "person": str},
    "labour_bill": {"period": PERIODS, "person": str},
    "get_finance_summary": {"period": PERIODS},
    "site_summary": {"period": PERIODS, "site": str},
    "order_status": {"person": str, "item": str, "status": ("ready", "delivered")},
    "correct_last": {"old": float, "new": float},
    "worker_advance": {"person": str, "amount": float},
    "business_insight": {"period": ("week", "month", "quarter"), "question": str},
    "pending_list": {"payable": bool},
    "get_balance": {"person": str},
    "get_stock": {"item": str},
    "adjust_stock": {"item": str, "qty": float, "unit": str},
    "set_min_stock": {"item": str, "qty": float},
    "galla": {"counted": float},
    "make_bill": {"person": str, "items": list, "paid": bill_payment},
    "add_entries": {"entries": list},
    "text_task": {"source": ("box", "selected", "message", "clipboard", "last_answer"), "task": str,
                  "instruction": str},
    "read_screen": {"action": ("stock", "bill", "explain", "to_account", "measurements")},
}


# Details a tool cannot do without (U3 generic slot follow-up): asked once, without a model call.
REQUIRED: dict[str, list[str]] = {
    "adjust_stock": ["item", "qty"], "set_min_stock": ["item", "qty"], "site_summary": ["site"],
    "order_status": ["person", "status"], "correct_last": ["old", "new"],
    "worker_advance": ["person", "amount"],
}
SLOT_QUESTIONS = {
    "item": {"hi": "कौन सा सामान?", "mr": "कोणता माल?", "en": "Which item?"},
    "qty": {"hi": "कितना?", "mr": "किती?", "en": "How much?"},
    "site": {"hi": "कौन सी साइट?", "mr": "कोणती साइट?", "en": "Which site?"},
    "person": {"hi": "किसका?", "mr": "कोणाचे?", "en": "Whose?"},
    "amount": {"hi": "कितने रुपये?", "mr": "किती रुपये?", "en": "How much money?"},
    "status": {"hi": "तैयार है या दे दिया?", "mr": "तयार आहे की दिले?", "en": "Ready, or handed over?"},
    "old": {"hi": "कौन सा नंबर बदलना है, और नया क्या है?", "mr": "कोणता आकडा बदलायचा, आणि नवा कोणता?",
            "en": "Which number should change, and to what?"},
    "new": {"hi": "नया नंबर क्या है?", "mr": "नवा आकडा कोणता?", "en": "What is the right number?"},
}


def missing_slot(name: str, args: dict) -> str | None:
    """The first required detail the plan left empty, else None."""
    return next((k for k in REQUIRED.get(name, []) if args.get(k) in (None, "", [])), None)


def clean_args(name: str, args: dict) -> tuple[dict, list[str]]:
    """(args the tool may use, keys dropped)."""
    schema = ARG_SCHEMA.get(name)
    if not schema or not isinstance(args, dict):
        return (args if isinstance(args, dict) else {}), []
    out, dropped = {}, []
    for k, v in args.items():
        rule = schema.get(k)
        if rule is None or v is None:
            out[k] = v
        elif isinstance(rule, tuple):
            (out.__setitem__(k, v) if v in rule else dropped.append(k))
        elif rule is float:
            try:
                if isinstance(v, bool):
                    raise ValueError
                out[k] = float(v)
            except (TypeError, ValueError):
                dropped.append(k)
        elif rule is bool:
            (out.__setitem__(k, v) if isinstance(v, bool) else dropped.append(k))
        elif rule is str:
            (out.__setitem__(k, v) if isinstance(v, str) else dropped.append(k))
        elif rule is list:
            (out.__setitem__(k, v) if isinstance(v, list) else dropped.append(k))
        elif callable(rule):
            try:
                out[k] = rule(v)
            except (TypeError, ValueError):
                dropped.append(k)
    return out, dropped


@lru_cache
def read(name: str, folder: str = "planner") -> str:
    # Normalised line endings: a Windows checkout must not change the prompt.
    return (PROMPT_DIR / folder / name).read_text(encoding="utf-8").replace("\r\n", "\n")


@lru_cache
def tool_blocks(section: str, folder: str = "planner") -> tuple[str, tuple[tuple[str, str], ...], str]:
    """(head, ((tool, block), ...), tail) of a tools section; head + blocks + tail == the file."""
    lines = read(section, folder).split("\n")
    head: list[str] = []
    blocks: list[list] = []
    tail: list[str] = []
    for line in lines:
        m = _TOOL_LINE.match(line)
        if m:
            blocks.append([m.group(1), [line]])
        elif blocks and line.startswith("    "):
            blocks[-1][1].append(line)
        elif blocks:
            tail.append(line)
        else:
            head.append(line)
    join = "\n".join
    head_s = join(head) + "\n" if head else ""
    return head_s, tuple((n, join(b) + "\n") for n, b in blocks), join(tail)


def all_tools() -> list[str]:
    return [n for s in SECTIONS for n, _ in tool_blocks(s)[1]]


def allowed_tools(c: C) -> set[str]:
    caps = profiles.caps(c.biz)
    modules = set((c.biz.profile_json or {}).get("modules") or [])
    extra = set(((profiles.of(c.biz).get("planner") or {}).get("extra_tools")) or [])
    out = set()
    for name in all_tools():
        need = TOOL_NEEDS.get(name)
        if (need is None or name in extra or (need[0] == "cap" and caps.get(need[1]))
                or (need[0] == "module" and need[1] in modules and need[1] in catalog.MODULES)):
            out.add(name)
    return out


# ReAct (read-only reasoning, services/react.py): the same gating for its own tools.
REACT_NEEDS: dict[str, tuple[str, str]] = {"check_stock": ("cap", "stock"), "stock_list": ("cap", "stock")}


def react_tools(c: C) -> set[str]:
    caps = profiles.caps(c.biz)
    return {n for n, _ in tool_blocks("tools.md", "react")[1]
            if n not in REACT_NEEDS or caps.get(REACT_NEEDS[n][1])}


def react_system(c: C) -> str:
    """ReAct's system prompt from backend/prompts/react/ with only the tools this business can use
    (a business with stock gets today's prompt unchanged)."""
    keep = react_tools(c)
    head, blocks, tail = tool_blocks("tools.md", "react")
    return (read("intro.md", "react") + head + "".join(b for n, b in blocks if n in keep) + tail
            + read("rules.md", "react"))


def planner_system(c: C) -> tuple[str, str]:
    """(system prompt, version): base + the tool docs this business can use + rules."""
    keep = allowed_tools(c)
    parts = [read("intro.md")]
    for section in SECTIONS:
        head, blocks, tail = tool_blocks(section)
        parts.append(head + "".join(b for n, b in blocks if n in keep) + tail)
    parts.append(read("rules.md"))
    system = "".join(parts)
    return system, hashlib.sha1(system.encode()).hexdigest()[:10]
