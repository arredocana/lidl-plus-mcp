import json
from collections import defaultdict
from decimal import Decimal
from html.parser import HTMLParser
import re

import httpx

from . import Snapshot, brand_name, cents, format_size, get, json_data, offer, percent, safe_url, timestamp


SITE = "https://www.lidl.es"
STORES = "https://stores.lidlplus.com/api/v4/ES"
API = "https://offers.lidlplus.com/app/api/v4/ES"
PAGES = ("ofertas-semanales/a10089449", "ofertas-proxima-semana/a10088432")


def store_product_key(ids, offer_id, size, unit):
    return "lidl:store:"+(",".join(ids) or offer_id)+f":{size}:{unit}"


class Grid(HTMLParser):
    def __init__(self):
        super().__init__()
        self.cards = []

    def handle_starttag(self, tag, attrs):
        data = dict(attrs).get("data-grid-data")
        if data:
            self.cards.append(json.loads(data, parse_float=Decimal))


def stores(client, postal):
    return [dict(code=s["storeKey"], label=s["name"], address=s["address"], province=s.get("province"))
            for s in json_data(get(client, STORES)) if s.get("postalCode")==postal]


def store_offer(row, url):
    box = row.get("priceBox") or {}
    text = box.get("discountMessage")
    kind = row.get("offerType")
    name = row["title"]
    ids = sorted(str(i) for i in row.get("productIds") or [])
    size, unit = format_size(row.get("packaging") or name)
    price = cents(box.get("largePartNumeric")) if kind == "StoreSpecialPriceDiscount" else None
    old = cents(box.get("smallPartNumeric")) if box.get("strikethrough") and price is not None else None
    mechanic = "price" if price is not None else "conditional"
    count = None
    if kind == "StorePercentageOnXUnitDiscount":
        mechanic = "nth_unit"
        match = re.search(r"^(\d+)",text or "")
        count = int(match[1]) if match else None
    is_weight = "granel" in (name+" "+str(row.get("packaging") or "")).lower()
    rate_unit = "kg" if is_weight and price is not None and re.search(r"€/\s*kg|^kg$",str(row.get("pricePerUnit") or ""),re.I) else None
    if is_weight:
        size,unit = None,None
    return offer(name,store_product_key(ids,str(row["id"]),size,unit),row["id"],
                 timestamp(row.get("startValidityDateUTC") or (row.get("startValidityDate") or "")[:10]),
                 timestamp(row.get("endValidityDateUTC") or (row.get("endValidityDate") or "")[:10]),
                 pack_cents=None if is_weight else price, original_cents=None if is_weight else old,
                 displayed_cents=price if is_weight else None, displayed_original=old if is_weight else None,
                 rate_unit=rate_unit or ({"g":"kg","ml":"l"}.get(unit) if price is not None and size else None),
                 unit_cents=price if rate_unit else ((price*1000+size//2)//size if price is not None and size and unit in ("g","ml") else None),
                 size=size, unit=unit, mechanic=mechanic,
                 minimum_units=count, announced_discount=percent(text), conditions=text or row.get("pricePerUnit"),
                 loyalty=None, coupon=None, brand=brand_name(row.get("brand")), category=None,
                 references={"productIds":ids},
                 image=safe_url(SITE,row.get("imageUrl")), url=url, format=row.get("packaging"),
                 upstream_type=kind)


def web_prices(data):
    for field in ("currentPrice","futurePrices","currentLidlPlusPrice","futureLidlPlusPrices"):
        prices = data.get(field) or []
        for value in prices if isinstance(prices,list) else [prices]:
            loyalty = "LidlPlus" in field
            envelope = {}
            while isinstance(value,dict) and isinstance(value.get("price"),dict):
                envelope.update({k:v for k,v in value.items() if k!="price"})
                value = value["price"]
            if isinstance(value,dict) and value.get("price") is not None:
                yield {**envelope,**value},loyalty


def available_provinces(card, price_regions):
    by_name = defaultdict(set)
    for region in (card.get("regionsV2") or {}).values():
        name = region.get("regionName")
        if name:
            by_name[name].add(region.get("regionPriceId") if region.get("status")=="ONLINE" else None)
    valid = set(price_regions)
    return sorted(name for name, keys in by_name.items() if keys and keys<=valid)


def web_offers(html, url):
    grid = Grid()
    grid.feed(html)
    if not grid.cards:
        raise ValueError("lidl_grid")
    for card in grid.cards:
        region_prices = card.get("regionsPrices") or {}
        if not region_prices:
            continue
        product_id = str(card["productId"])
        source_category = (card.get("keyfacts") or {}).get("wonCategoryPrimary")
        grouped = defaultdict(list)
        for region, prices in region_prices.items():
            for value, loyalty in web_prices(prices):
                grouped[(json.dumps(value,sort_keys=True,default=str),loyalty)].append(region)
        for (raw,loyalty),regions in grouped.items():
            value = json.loads(raw)
            pack = (value.get("packaging") or {}).get("text")
            size,unit = format_size(pack or card["title"])
            base = value.get("basePrice") or {}
            base_unit = base.get("unit")
            amount = cents(value["price"])
            old = cents(value.get("oldPrice"))
            discount = value.get("discount") or {}
            start = timestamp(value.get("startDate"))
            end = timestamp(value.get("endDateExclusive"),exclusive=True) if value.get("endDateExclusive") else timestamp(value.get("endDate"))
            # A regional website price can be a unit rate. Require an explicit
            # quantity/basis before using it as the price of a package.
            basis = str(base_unit or "").lower()
            unit_label = (pack or "").strip().casefold()
            rate_unit = unit_label if unit_label in ("kg","l") else None
            title_size,title_unit = format_size(card["title"])
            granel = "granel" in (pack or "").lower() or "granel" in card["title"].lower()
            if granel:
                rate_unit = rate_unit or ("kg" if "kg" in (basis+" "+str(pack).lower()) else None)
                size,unit = None,None
            elif rate_unit:
                # A bare "Kg" or "L" labels the basis. A separate quantity
                # in the product title may specify the actual package.
                size,unit = title_size,title_unit
            pack_price = amount if size and not rate_unit else None
            pack_old = old if size and not rate_unit else None
            if rate_unit and size and unit=={"kg":"g","l":"ml"}[rate_unit]:
                pack_price = int((amount*size+500)//1000)
                pack_old = int((old*size+500)//1000) if old is not None else None
            identity = product_id+":"+str(int(loyalty))+":"+",".join(sorted(regions))
            # The public Lidl Plus price is a card offer if explicitly labelled
            # and there is no indicated footnote or coupon condition.
            card_offer = (loyalty and value.get("lidlPlusText")=="Con Lidl Plus"
                          and value.get("hasStar") is False and not discount.get("discountHasStar")
                          and not re.search(r"cup[oó]n",json.dumps(card.get("disclaimers") or [],ensure_ascii=False),re.I))
            yield offer(card["title"],"lidl:web:"+product_id,identity,start,end,
                        pack_cents=pack_price, original_cents=pack_old, displayed_cents=amount, displayed_original=old,
                        unit_cents=amount if rate_unit else None, rate_unit=rate_unit,
                        size=size, unit=unit, format=pack, mechanic="campaign", loyalty=loyalty,
                        coupon=None if loyalty and not card_offer else False,
                        announced_discount=percent(str(discount.get("percentageDiscount",""))+"%"),
                        conditions="Con Lidl Plus" if loyalty else None, regions=sorted(regions),
                        provinces=available_provinces(card,regions) if card.get("store") is True else [],
                        brand=brand_name(card.get("brand")),
                        image=safe_url(SITE,card.get("image")), url=safe_url(SITE,card.get("canonicalUrl")) or url,
                        references={"ians":card.get("ians") or [],"productId":product_id},
                        source_category=source_category, category=source_category)


def snapshots(client, scope, province=None):
    url = f"{API}/{scope}/offers"
    try:
        data = json_data(get(client,url))
        records = data["offers"]
        if not isinstance(records,list):
            raise ValueError("lidl_offers")
        rows = [store_offer(row,SITE+"/c/store/"+PAGES[0]) for row in records]
        store_batch = Snapshot("store",scope,url,rows, data.get("totalOffers") != len(records))
    except (httpx.HTTPError, ValueError, KeyError, TypeError, ArithmeticError):
        store_batch = Snapshot("store",scope,url,[],True)
    weekly = []
    for n,path in enumerate(PAGES):
        url = f"{SITE}/c/store/{path}"
        try:
            rows = list(web_offers(get(client,url).text,url))
            if n==0:
                weekly=rows
            yield Snapshot(f"web-{n}","web",url,rows,not rows)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, ArithmeticError):
            yield Snapshot(f"web-{n}","web",url,[],True)
    for row in store_batch.offers:
        ids = {x.lstrip("0") for x in row["references"]["productIds"]}
        candidates = [web for web in weekly if province in web["provinces"]
            and ids.intersection(str(ian).lstrip("0") for ian in web["references"]["ians"])
            and row["starts"]==web["starts"] and row["ends"]==web["ends"]
            and row["pack_cents"] is not None and row["pack_cents"]==web["pack_cents"]
            and (row["size"] is None or (row["size"],row["unit"])==(web["size"],web["unit"]))]
        policies = {(web["loyalty"],web["coupon"]) for web in candidates}
        categories = {web["category"] for web in candidates if web.get("category")}
        if len(categories)==1:
            row["category"] = categories.pop()
        if len(policies)==1:
            row["loyalty"],row["coupon"] = policies.pop()
            if row["size"] is None:
                sizes = {(web["size"],web["unit"]) for web in candidates}
                if len(sizes)==1:
                    row["size"],row["unit"] = sizes.pop()
                    row["product_key"] = store_product_key(row["references"]["productIds"],
                                                          row["external_id"],row["size"],row["unit"])
    yield store_batch
