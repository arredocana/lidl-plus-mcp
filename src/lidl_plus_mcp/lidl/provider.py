"""Printed receipts, including separately identified refunds."""
import re
from decimal import Decimal
from html.parser import HTMLParser

from .normalize import normalize_ticket, parse_amount

PARSER_VERSION = 1
MONEY = r"-?\d[\d.]*,\d{2}"


class PrintedFields(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.lines = {}
        self.parts = []
        self.stack = []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "span":
            attrs = dict(attrs)
            key = attrs.get("id")
            self.stack.append(key)
            if key:
                self.lines.setdefault(key, ({}, []))[0].update(attrs)

    def handle_endtag(self, tag):
        if tag == "span" and self.stack:
            self.stack.pop()

    def handle_data(self, text):
        self.parts.append(text)
        if self.stack and self.stack[-1]:
            self.lines[self.stack[-1]][1].append(text)

    def totals(self):
        taxes, tenders = [], []
        total = None
        for key, (attrs, parts) in self.lines.items():
            text = "".join(parts).strip()
            if key.startswith("purchase_summary") and re.match(r"^TOTAL\s", text):
                match = re.search(f"({MONEY})$", text)
                if match:
                    total = parse_amount(match[1])
            if "data-tax-base-amount" in attrs:
                gross = parse_amount(attrs["data-tax-base-amount"])
                vat = parse_amount(attrs["data-tax-amount"])
                taxes.append((attrs["data-tax-type"], attrs["data-tax-percentage"], gross-vat, vat, gross))
            if "data-tender-description" in attrs:
                amount = re.search(f"({MONEY})$", text)
                tenders.append((attrs["data-tender-description"], parse_amount(amount[1]) if amount else None))
        savings = re.search(r"Desc\. total en compra[¦\s]*(" + MONEY + ")", " ".join(self.parts), re.I)
        return total, taxes, tenders, parse_amount(savings[1]) if savings else None


def documents(raw):
    for parent, obj in [(None, raw)] + [(raw["id"], child) for child in raw.get("returnedHtmlTickets") or []]:
        fields = PrintedFields(obj["htmlPrintedReceipt"])
        total, taxes, tenders, savings = fields.totals()
        data = obj
        if parent:
            if total is None:
                raise ValueError("missing printed refund total")
            data = dict(obj, id=obj["ticketId"], store=raw["store"], totalAmount=Decimal(total).scaleb(-2))
        receipt = normalize_ticket(data)
        if receipt["warnings"] or not receipt["id"] or sum(i["net_cents"] for i in receipt["items"]) != receipt["total_cents"]:
            raise ValueError("unreconciled receipt")
        if taxes and sum(t[-1] for t in taxes) != receipt["total_cents"]:
            raise ValueError("unreconciled tax summary")
        yield receipt, parent, taxes, tenders, savings, (obj.get("collectingModel") or {}).get("points")
