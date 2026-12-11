"""Read Lidl Plus coupons using the same serialized renewal as receipt sync."""
import re
from urllib.request import Request

from .client import SessionExpired, TransportError, exchange, request_json
from ..offers import timestamp

URL = "https://coupons.lidlplus.com/app/api/v4/promotionslist"


def text(value):
    return value.strip() if isinstance(value,str) and value.strip() else None


def date(value):
    try:
        return timestamp(value)
    except (ValueError, TypeError, OverflowError, OSError, AttributeError):
        return None


def normalize(payload):
    sections = payload.get("sections")
    if not isinstance(sections,list):
        raise TransportError()
    coupons = {}
    for section in sections:
        if not isinstance(section,dict) or not isinstance(section.get("promotions"),list):
            raise TransportError()
        for row in section["promotions"]:
            if not isinstance(row,dict) or not isinstance(row.get("isActivated"),bool):
                raise TransportError()
            identifier = text(row.get("id")) or text(row.get("promotionId"))
            title = text(row.get("title"))
            if not identifier or not title:
                raise TransportError()
            dates = row.get("validity") or {}
            discount = row.get("discount") or {}
            availability = row.get("availability") or {}
            if not all(isinstance(x,dict) for x in (dates, discount, availability)):
                raise TransportError()
            articles = row.get("articleIds") or []
            if not isinstance(articles,list):
                raise TransportError()
            coupons[identifier] = {
                "id": identifier,
                "title": title,
                "activated": row["isActivated"],
                "starts": date(dates.get("start")),
                "ends": date(dates.get("end")),
                "discount": text(discount.get("title")),
                "description": text(discount.get("description")),
                "channel": text(row.get("channel")),
                "availability": text(availability.get("text")),
                "article_ids": sorted({str(x) for x in articles
                                       if isinstance(x,(int,str)) and re.fullmatch(r"\d{1,14}",str(x))}),
            }
    return sorted(coupons.values(),key=lambda x: (x["ends"] or "9999", x["title"].casefold(),x["id"]))


def fetch(credentials, scope):
    refresh = credentials.read()
    if not refresh:
        raise SessionExpired("Sign in to Lidl Plus again")
    tokens = exchange({"grant_type":"refresh_token","refresh_token":refresh})
    if tokens.get("refresh_token"):
        credentials.save(tokens["refresh_token"])
    if not tokens.get("access_token"):
        raise TransportError()
    headers = {
        "Authorization":"Bearer "+tokens["access_token"], "Country":"ES",
        "Accept-Language":"es-ES", "Accept":"application/json", "store-id":scope,
        "action-location":"app_couponslist", "App-Version":"17.0.5",
        "Operating-System":"Android", "App":"com.lidlplus.app",
    }
    return normalize(request_json(Request(URL,headers=headers,method="GET")))
