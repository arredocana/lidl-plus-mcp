"""Adapters for Lidl promotion feeds."""
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from time import sleep
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

MADRID = ZoneInfo("Europe/Madrid")


@dataclass
class Snapshot:
    source: str
    scope: str
    url: str
    offers: list
    partial: bool = False
    issue: str | None = None


def get(client, url):
    for attempt in range(3):
        try:
            response = client.get(url, headers={"Accept-Language":"es-ES","Accept":"application/json, text/html"})
            if response.status_code not in (429,500,502,503,504) or attempt == 2:
                return response.raise_for_status()
            retry = response.headers.get("Retry-After")
            if retry:
                try:
                    delay = float(retry) if retry.isdigit() else (parsedate_to_datetime(retry) - datetime.now().astimezone()).total_seconds()
                    if delay > 15:
                        response.raise_for_status()
                except (ValueError, TypeError):
                    delay = 2 ** attempt
                sleep(max(0, delay))
                continue
        except httpx.TransportError:
            if attempt == 2:
                raise
        sleep(2 ** attempt)


def json_data(response):
    return json.loads(response.content, parse_float=Decimal)


def rounded(value):
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def cents(value):
    if value is None or value == "":
        return None
    value = Decimal(str(value).replace(",", "."))
    return rounded(value * 100) if value.is_finite() and value >= 0 else None


def timestamp(value, exclusive=False, timezone=MADRID):
    if isinstance(value, (int, Decimal)):
        return datetime.fromtimestamp(int(value)-(1 if exclusive else 0), timezone).date().isoformat()
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z","+00:00"))
    if dt.tzinfo:
        dt = dt.astimezone(timezone)
    return (dt-timedelta(seconds=int(exclusive))).date().isoformat()


def format_size(text):
    if re.search(r"aprox|\d\s*[-–]\s*\d", text or "", re.I):
        return None, None
    match = re.search(r"(?<![\d.,])(?:(\d+)\s*[x×]\s*)?(\d+(?:[.,]\d+)?)\s*(kg|g|ml|cl|l|ud(?:s)?|unidades?)\b", text or "", re.I)
    if not match:
        return None, None
    count, amount, unit = match.groups()
    unit = unit.lower()
    units = {"kg":("g",1000),"g":("g",1),"l":("ml",1000),"cl":("ml",10),"ml":("ml",1)}
    measure, scale = units.get(unit, ("ud",1))
    size = Decimal(amount.replace(",",".")) * scale * int(count or 1)
    return (int(size) if size == size.to_integral_value() else float(size)), measure


def verified_gtin(value):
    digits = str(value or "").strip()
    if len(digits) not in (8,12,13,14) or not re.fullmatch(r"[0-9]+",digits):
        return None
    code = digits.zfill(14)
    if int(code) and sum(int(digit)*(3 if i%2 else 1) for i,digit in enumerate(reversed(code)))%10==0:
        return code
    return None


def percent(text):
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text or "")
    return float(match[1].replace(",",".")) if match else None


def safe_url(base, path):
    if not isinstance(path,str) or not path:
        return None
    url = urljoin(base,path)
    parsed = urlsplit(url)
    return url if parsed.scheme == "https" and parsed.netloc and not parsed.username else None


def brand_name(value):
    if isinstance(value,dict):
        value = value.get("name")
    return value.strip() if isinstance(value,str) and value.strip() not in ("","-") else None


def offer(name, key, external, start, end, **fields):
    if not name or not key:
        raise ValueError("product_identity")
    price, original = fields.get("pack_cents"), fields.get("original_cents")
    calculated = None
    if fields.get("mechanic") in ("price","campaign") and original and price is not None and price < original:
        calculated = round((original-price)*100/original,2)
    return dict(name=name, normalized_name=" ".join(name.casefold().split()), product_key=key,
                external_id=str(external), starts=start, ends=end, currency="EUR",
                calculated_discount=calculated, **fields)
