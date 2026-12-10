"""parchi: turn a WhatsApp order message into a structured cash-on-delivery order.

    >>> from parchi import parse_order
    >>> o = parse_order('''2 kala kurta M size
    ... 1 dupatta laal
    ... total 4500, 500 advance easypaisa kar diya
    ... Ali Raza
    ... House 12 St 5 G-9/2 isb 0300-1234567''')
    >>> [(i.qty, i.name, i.color, i.size) for i in o.items]
    [(2, 'kurta', 'black', 'M'), (1, 'dupatta', 'red', None)]
    >>> o.total, o.advance, o.cod_amount, o.payment
    (4500, 500, 4000, 'partial advance (easypaisa)')
    >>> o.customer_name, o.address['city'], o.phones
    ('Ali Raza', 'Islamabad', ['+923001234567'])

Pakistani small sellers take most orders as free text on WhatsApp and
Instagram, in Roman Urdu, English and Urdu: quantities as words ("do",
"teen"), colours in Urdu ("kala", "laal"), amounts as "4.5k" or "Rs 4,500/-",
the address and phone on one line. `parchi` (Urdu: slip, chit) builds the
order record a courier booking needs, says what is still missing, and drafts
the Roman Urdu confirmation message sellers send before dispatch.

Amounts come from `raqam`, addresses and phones from `pata`.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence

import pata
from raqam import extract as extract_amounts

__version__ = "0.1.0"

# ---------------------------------------------------------------------------
# Lexicon
# ---------------------------------------------------------------------------

QTY_WORDS = {
    "ek": 1, "aik": 1, "one": 1, "do": 2, "two": 2, "teen": 3, "tin": 3, "three": 3, "char": 4, "chaar": 4, "four": 4,
    "paanch": 5, "panch": 5, "five": 5, "chay": 6, "chhe": 6, "chey": 6, "six": 6, "saat": 7, "seven": 7, "aath": 8,
    "eight": 8, "nau": 9, "nine": 9, "das": 10, "dus": 10, "ten": 10, "darjan": 12, "dozen": 12,
}
COLORS = {
    "black": ["black", "kala", "kaala", "kali", "kaali", "siyah"], "white": ["white", "safaid", "safed", "sufaid", "chitta"],
    "red": ["red", "laal", "lal"], "blue": ["blue", "neela", "nila", "neeli"], "green": ["green", "hara", "hari", "sabz"],
    "yellow": ["yellow", "peela", "pila", "peeli"], "pink": ["pink", "gulabi"], "brown": ["brown", "bhoora", "bhura"],
    "grey": ["grey", "gray", "surmai"], "maroon": ["maroon", "mehroon", "maroon colour"], "navy": ["navy", "navy blue"],
    "purple": ["purple", "jamni"], "orange": ["orange", "narangi"], "golden": ["golden", "gold"], "silver": ["silver"],
    "off-white": ["off white", "off-white"], "beige": ["beige", "skin"], "mustard": ["mustard"], "teal": ["teal"],
}
_COLOR_RX = re.compile(
    r"\b(" + "|".join(sorted((re.escape(v) for vs in COLORS.values() for v in vs), key=len, reverse=True)) + r")\b", re.I)
_COLOR_OF = {v: k for k, vs in COLORS.items() for v in vs}

_SIZE_RX = re.compile(
    r"\b(?:size\s*[:#-]?\s*)(xxxl|xxl|xl|xs|3xl|2xl|s|m|l|small|medium|large|\d{1,2})\b"
    r"|\b(xxxl|xxl|xl|xs|3xl|2xl|s|m|l|small|medium|large|\d{1,2})\s*(?:size|no\.?\s*size)\b"
    r"|(?<![\w-])(XXXL|XXL|XL|XS|3XL|2XL|S|M|L|small|medium|large)(?![\w-])",
    re.I,
)
_SIZE_NORM = {"small": "S", "medium": "M", "large": "L", "2xl": "XXL", "3xl": "XXXL"}

_QTY_RX = re.compile(
    r"^\s*(?:(\d{1,3})\s*(?:x|pcs?|pieces?|qty|nos?|adad|ada?d)?\b|x\s*(\d{1,3})\b|(" + "|".join(QTY_WORDS) + r")\b)\s*",
    re.I,
)
_QTY_TAIL_RX = re.compile(r"\b(?:x\s*(\d{1,3})|(\d{1,3})\s*(?:pcs?|pieces?|qty|nos?))\b", re.I)

_TOTAL_KW = re.compile(r"\b(total|ttl|bill|kul|grand|net|amount|payable|sab\s+mila\s+ke|sub\s*total)\b", re.I)
_ADVANCE_KW = re.compile(r"\b(advance|adv|paid|bhej\s+di(?:ya|a|e)?|kar\s+di(?:ya|a)?|transfer|jama|received|sent)\b", re.I)
_DELIVERY_KW = re.compile(r"\b(delivery|dc|d\.c|shipping|courier|charges)\b", re.I)
_PRICE_KW = re.compile(r"\b(each|per|price|rate|wala|wali|ka|ki|ke|@)\b|@", re.I)

_PRICE_LINE = re.compile(r"\b(price|rate|qeemat|keemat|kimat|cost)\b", re.I)
_PREPAID = re.compile(r"\b(easypaisa|easy\s*paisa|jazz\s*cash|jazzcash|sadapay|nayapay|bank\s+transfer|ibft|raast|"
                      r"meezan|hbl|ubl|mcb|alfalah)\b", re.I)
_COD = re.compile(r"\b(cod|c\.o\.d|cash\s+on\s+delivery|delivery\s+(?:pe|par|pr)\s+(?:paise|payment|pay|cash)|cash)\b", re.I)

_NAME_LABEL = re.compile(r"^\s*(?:name|naam|nam|customer|receiver|reciever|consignee)\s*(?:[:\-=]\s*|\s+)([^\d:]+)$", re.I)
_ADDR_LABEL = re.compile(r"^\s*(?:address|adress|addres|add|pata|location)\s*[:\-=]\s*(.+)$", re.I)
_PHONE_LABEL = re.compile(r"^\s*(?:phone|ph|cell|mobile|mob|number|no|contact|whatsapp)\s*[:\-=#]?\s*$", re.I)
_CHATTER = re.compile(r"^\s*(?:salam|aoa|assalam|asalam|hi|hello|bhai|sir|madam|plz|please|order|shukriya|thanks|"
                      r"jazak|ji|g|ok)\b", re.I)
_FILLER = re.compile(r"\b(?:bhai|sir|plz|please|chahiye|chahye|chaiye|bhejna|bhej\s+dein|send|order|mujhe|mjhe|"
                     r"ka|ki|ke|wala|wali|wale|and|aur|or|size|color|colour|rang|qty|pcs?|piece|pieces|of|each|per|piece)\b", re.I)


# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass
class Item:
    qty: int
    name: str
    size: Optional[str] = None
    color: Optional[str] = None
    unit_price: Optional[int] = None
    line: str = ""


@dataclass
class Issue:
    code: str
    message: str
    question_ur: str


@dataclass
class Order:
    raw: str
    items: List[Item] = field(default_factory=list)
    customer_name: Optional[str] = None
    phones: List[str] = field(default_factory=list)
    address: Optional[Dict] = None
    total: Optional[int] = None
    advance: Optional[int] = None
    delivery_charge: Optional[int] = None
    payment: Optional[str] = None
    cod_amount: Optional[int] = None
    issues: List[Issue] = field(default_factory=list)

    @property
    def status(self) -> str:
        return "ready" if not self.issues else "needs_info"

    def confirmation_ur(self) -> str:
        """Roman Urdu confirmation message, the kind sellers send before booking the courier."""
        lines = ["Assalam o Alaikum" + (f" {self.customer_name}" if self.customer_name else "") + "! Apna order confirm karein:"]
        for it in self.items:
            extra = ", ".join(x for x in (it.color and it.color.title(), it.size and f"size {it.size}") if x)
            lines.append(f"- {it.qty} x {it.name.title()}" + (f" ({extra})" if extra else ""))
        if self.total is not None:
            lines.append(f"Total: Rs {self.total:,}" + (f" (delivery Rs {self.delivery_charge:,} shamil)"
                                                         if self.delivery_charge else ""))
        if self.advance:
            lines.append(f"Advance mila: Rs {self.advance:,}")
        if self.cod_amount is not None:
            lines.append(f"Delivery par dena hoga: Rs {self.cod_amount:,}")
        if self.address:
            lines.append(f"Pata: {self.address['formatted']}")
        if self.phones:
            lines.append(f"Phone: {self.phones[0]}")
        if self.issues:
            lines.append("")
            lines.extend(i.question_ur for i in self.issues)
        else:
            lines.append("Confirm karne ke liye 1 likhein, cancel ke liye 2.")
        return "\n".join(lines)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status
        d["confirmation_ur"] = self.confirmation_ur()
        return d


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _int(v) -> int:
    return int(round(float(v)))


def _address_score(a: "pata.Address") -> int:
    keys = ("house", "unit", "street", "road", "block", "sector", "phase", "area", "mohalla", "village", "landmark",
            "building", "city", "district")
    return sum(1 for k in keys if getattr(a, k))


def _segments(text: str) -> List[str]:
    segs: List[str] = []
    for ln in re.split(r"[\n\r]+", text):
        ln = ln.strip(" \t-•*")
        if ln:
            segs.append(ln)
    if len(segs) == 1:  # one-line order: split on full stops and " | "
        segs = [s.strip() for s in re.split(r"(?<=[a-z0-9)])[.!?]\s+|\s+\|\s+", segs[0], flags=re.I) if s.strip()]
    return segs


def _strip_amount_text(seg: str, amounts) -> str:
    out = seg
    for a in sorted(amounts, key=lambda a: -a.start):
        out = out[:a.start] + " " + out[a.end:]
    return out


def _parse_item(seg: str, price: Optional[int], allow_empty: bool = False) -> Optional[Item]:
    work = _LEAD_FILLER.sub("", seg)
    qty = None
    m = _QTY_RX.match(work)
    if m:
        g = m.group(1) or m.group(2)
        qty = int(g) if g else QTY_WORDS[m.group(3).lower()]
        work = work[m.end():]
        d = re.match(r"\s*(dozen|darjan)\b\s*", work, re.I)
        if d and qty != 12:
            qty *= 12
            work = work[d.end():]
    else:
        m = _QTY_TAIL_RX.search(work)
        if m:
            qty = int(m.group(1) or m.group(2))
            work = work[:m.start()] + " " + work[m.end():]
    size = None
    m = _SIZE_RX.search(work)
    if m:
        raw = next(g for g in m.groups() if g)
        size = _SIZE_NORM.get(raw.lower(), raw.upper())
        work = work[:m.start()] + " " + work[m.end():]
    color = None
    m = _COLOR_RX.search(work)
    if m:
        color = _COLOR_OF[m.group(1).lower()]
        work = work[:m.start()] + " " + work[m.end():]
    name = _FILLER.sub(" ", work)
    name = re.sub(r"[^\w\s'-]", " ", name)
    name = re.sub(r"\b\d+\b", " ", name)
    name = re.sub(r"\s+", " ", name).strip().lower()
    name = re.sub(r"^(?:salam|aoa|assalam\w*|hi|hello|g|ji)\b\s*", "", name)
    if qty is None and not (size or color or price):
        return None
    if not name and not (allow_empty and qty is not None):
        return None
    return Item(qty or 1, name, size, color, price, seg)


_LEAD_FILLER = re.compile(r"^(?:\s*(?:salam|aoa|assalam\w*|bhai|sir|madam|mujhe|mjhe|muje|plz|please|order|ji|g|hi|"
                          r"hello|yeh|ye|mera|meri)\b[\s,!:]*)+", re.I)
_ITEM_SPLIT = re.compile(r"\s*(?:,|\+|&|\baur\b|\band\b|\bor\b)\s*", re.I)


def _parse_items(seg: str, price: Optional[int]) -> List[Item]:
    """Items in one line. "do lawn suit white, aur ek shawl" -> two items; "2 kurtay medium, 1 large" reuses the name."""
    parts = [p for p in _ITEM_SPLIT.split(seg) if p.strip()]
    if len(parts) > 1:
        items: List[Item] = []
        for part in parts:
            it = _parse_item(part, None, allow_empty=True)
            if it is None:
                if items and (_COLOR_RX.search(part) or _SIZE_RX.search(part)):
                    continue
                items = []
                break
            if not it.name and items:
                it.name = items[-1].name
            if it.name:
                items.append(it)
        if len(items) > 1:
            if price is not None:
                items[-1].unit_price = price
            return [i for i in items if not _CHATTER.match(i.name) and len(i.name) <= 40]
    it = _parse_item(seg, price)
    return [it] if it and not _CHATTER.match(it.name) and len(it.name) <= 40 else []


def parse_order(text: str) -> Order:
    """Parse one free-text order message."""
    o = Order(raw=text)
    o.phones = pata.parse(text).phones
    segs = _segments(text)
    addr_parts: List[str] = []
    name_candidates: List[str] = []
    stated_total = None

    for seg in segs:
        body = seg
        m = _NAME_LABEL.match(seg)
        if m:
            o.customer_name = _clean_name(m.group(1))
            continue
        labelled_addr = _ADDR_LABEL.match(seg)
        if labelled_addr:
            body = labelled_addr.group(1)
        if _PHONE_LABEL.match(re.sub(r"[\d+\-\s()]{10,}", "", seg)) and pata.parse(seg).phones:
            continue
        pa = pata.parse(body)
        no_phone = pata._PHONE_RX.sub(" ", body)
        amounts = [a for a in extract_amounts(no_phone)
                   if a.currency or a.value >= 50 or not re.fullmatch(r"\d{1,2}", a.text.strip())]

        if labelled_addr or (_address_score(pa) >= 2 and not _QTY_RX.match(body)) or (pa.sector and pa.house):
            addr_parts.append(no_phone)
            continue

        # money lines: total / advance / delivery charge
        rest = _strip_amount_text(no_phone, amounts)
        money_line = False
        for a in amounts:
            kind = _money_kind(no_phone, a)
            v = _int(a.value)
            if kind == "delivery":
                o.delivery_charge = v
            elif kind == "advance":
                o.advance = v
            elif kind == "total":
                stated_total = v
            money_line = money_line or kind is not None
        if _PREPAID.search(seg):
            method = _PREPAID.search(seg).group(1).lower().replace(" ", "")
            o.payment = f"prepaid ({method})"
        elif _COD.search(seg) and not o.payment:
            o.payment = "cod"
        if money_line:
            continue

        price = None
        if amounts and (_PRICE_KW.search(seg) or a_currency(amounts)):
            price = _int(amounts[-1].value)
        rest_words = _FILLER.sub(" ", re.sub(r"(?i)\b(rs|pkr|rupees?|rupay|total|cod)\b|[^\w\s]", " ", rest)).split()
        if amounts and not rest_words and stated_total is None:
            stated_total = _int(amounts[-1].value)      # a line that is only an amount: "Rs 3500"
            continue
        if amounts and _PRICE_LINE.search(seg) and o.items and not _QTY_RX.match(_LEAD_FILLER.sub("", rest)):
            target = next((i for i in o.items if i.name and i.name in seg.lower()), o.items[-1])
            target.unit_price = _int(amounts[-1].value)     # "price 2999", "bag ka price 1800"
            continue
        found = _parse_items(rest if amounts else body, price)
        if found:
            o.items.extend(found)
            continue
        if not amounts and _looks_like_name(seg):
            name_candidates.append(seg)

    if not o.customer_name and name_candidates:
        o.customer_name = _clean_name(name_candidates[0])
    if addr_parts:
        a = pata.parse(", ".join(addr_parts))
        d = a.to_dict()
        o.address = {k: d[k] for k in ("house", "street", "block", "sector", "phase", "area", "city", "province",
                                        "landmark", "formatted", "status") if k in d}
        o.address["issues"] = [i.code for i in a.issues]
        for i in a.issues:
            if i.severity == "error":
                o.issues.append(Issue("address_" + i.code, i.message, i.question_ur))

    # money reconciliation
    subtotal = sum(i.qty * i.unit_price for i in o.items) if o.items and all(i.unit_price for i in o.items) else None
    o.total = stated_total if stated_total is not None else (
        subtotal + (o.delivery_charge or 0) if subtotal is not None else None)
    if stated_total is not None and subtotal is not None and stated_total not in (subtotal, subtotal + (o.delivery_charge or 0)):
        o.issues.append(Issue("total_mismatch", f"Items add up to {subtotal:,} but the stated total is {stated_total:,}.",
                              f"Items ka hisaab Rs {subtotal:,} banta hai, total Rs {stated_total:,} likha hai. Sahi total kya hai?"))
    if o.advance and o.payment is None:
        o.payment = "partial advance"
    elif o.advance and o.payment and o.payment.startswith("prepaid") and o.total and o.advance < o.total:
        o.payment = "partial advance (" + o.payment[9:-1] + ")"
    if o.payment is None and o.total is not None:
        o.payment = "cod"
    if o.total is not None and o.payment != "prepaid" and not (o.payment or "").startswith("prepaid"):
        o.cod_amount = max(0, o.total - (o.advance or 0))
    elif o.total is not None:
        o.cod_amount = 0

    # what a seller still has to ask
    if not o.items:
        o.issues.insert(0, Issue("missing_items", "No items found.", "Aap ko kaun si cheez kitni chahiye?"))
    if o.total is None:
        o.issues.append(Issue("missing_total", "No total amount found.", "Order ka total amount confirm kar dein?"))
    if not o.phones:
        o.issues.append(Issue("missing_phone", "No phone number found.", "Rider ke liye apna phone number bhej dein?"))
    if not o.address:
        o.issues.append(Issue("missing_address", "No delivery address found.", "Apna poora pata (ghar no, gali, area, shehar) bhej dein?"))
    if not o.customer_name:
        o.issues.append(Issue("missing_name", "No customer name found.", "Parcel kis naam par bhejna hai?"))
    return o


def _money_kind(seg: str, a) -> Optional[str]:
    """Label an amount by the nearest money keyword in its line (within 25 characters)."""
    best, best_d = None, 26
    for kind, rx in (("total", _TOTAL_KW), ("advance", _ADVANCE_KW), ("delivery", _DELIVERY_KW)):
        for m in rx.finditer(seg):
            d = a.start - m.end() if m.end() <= a.start else m.start() - a.end if m.start() >= a.end else 0
            # a keyword after the amount ("500 advance") counts, but one before it binds tighter
            d = d if m.end() <= a.start else d + 1
            if d < best_d:
                best, best_d = kind, d
    return best


def a_currency(amounts) -> bool:
    return any(a.currency for a in amounts)


def _looks_like_name(seg: str) -> bool:
    words = seg.split()
    if not 1 <= len(words) <= 4 or re.search(r"\d", seg) or _CHATTER.match(seg):
        return False
    if _COLOR_RX.search(seg) or _SIZE_RX.search(seg) or _PREPAID.search(seg) or _COD.search(seg):
        return False
    return all(re.fullmatch(r"[A-Za-z.'\u0600-\u06ff-]+", w) for w in words)


def _clean_name(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" .,:-")
    return " ".join(w[:1].upper() + w[1:] if w.isascii() else w for w in s.split())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _bench(path: str) -> int:
    rows = [json.loads(ln) for ln in open(path, encoding="utf-8") if ln.strip()]
    ok_rows, hits = 0, {}
    misses = []
    for r in rows:
        o = parse_order(r["text"])
        got = {
            "items": [[i.qty, i.name, i.color, i.size] for i in o.items],
            "total": o.total, "advance": o.advance, "delivery_charge": o.delivery_charge, "cod_amount": o.cod_amount,
            "payment": o.payment, "customer_name": o.customer_name, "phones": o.phones,
            "city": (o.address or {}).get("city"), "status": o.status,
            "issues": sorted(i.code for i in o.issues),
        }
        good = True
        for k, want in r["expect"].items():
            h = got[k] == want
            hits.setdefault(k, [0, 0])
            hits[k][0] += h
            hits[k][1] += 1
            if not h:
                good = False
                misses.append(f"  MISS {k}: expected {want!r}, got {got[k]!r}  <- {r['text'][:60]!r}")
        ok_rows += good
    print(f"{ok_rows}/{len(rows)} orders fully correct")
    for k, (h, n) in sorted(hits.items()):
        print(f"  {k:<16} {h}/{n}")
    print("\n".join(misses))
    return 0 if ok_rows == len(rows) else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="parchi", description="Turn WhatsApp order messages into structured COD orders.")
    ap.add_argument("message", nargs="?", help="order text (use quotes; \\n for new lines)")
    ap.add_argument("--file", help="read one order from a file ('-' for stdin)")
    ap.add_argument("--json", action="store_true", help="print the order as JSON")
    ap.add_argument("--bench", metavar="JSONL", help="score labelled orders {text, expect:{field: value}}")
    ap.add_argument("--version", action="version", version=f"parchi {__version__}")
    args = ap.parse_args(argv)
    if args.bench:
        return _bench(args.bench)
    if args.file:
        text = (sys.stdin if args.file == "-" else open(args.file, encoding="utf-8")).read()
    elif args.message:
        text = args.message.replace("\\n", "\n")
    else:
        ap.print_help()
        return 2
    o = parse_order(text)
    if args.json:
        print(json.dumps(o.to_dict(), ensure_ascii=False, indent=2))
    else:
        for it in o.items:
            print(f"  item      {it.qty} x {it.name}" + "".join(f"  [{x}]" for x in (it.color, it.size) if x)
                  + (f"  @ {it.unit_price:,}" if it.unit_price else ""))
        for k in ("customer_name", "phones", "total", "advance", "delivery_charge", "payment", "cod_amount"):
            v = getattr(o, k)
            if v not in (None, []):
                print(f"  {k:<9} {v}")
        if o.address:
            print(f"  address   {o.address['formatted']}  ({o.address['status']})")
        print(f"  -> {o.status.upper()}\n")
        print(o.confirmation_ur())
    return 0 if o.status == "ready" else 1


if __name__ == "__main__":
    sys.exit(main())
