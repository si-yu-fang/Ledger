import base64
import io
import json
import os
import re
import sys
import unicodedata
from datetime import date, timedelta
from itertools import combinations

LONG_SIDE = 2200
WHOLE = {"JPY", "TWD", "KRW", "ISK", "HUF"}
TOTALS = {
    "TOTAL": 2, "TOTALT": 3, "TOTALE": 3, "TOTAAL": 3, "BALANCE DUE": 4, "AMOUNT DUE": 4, "TOTAL DUE": 4, "TOTAL TO PAY": 4, "GRAND TOTAL": 4,
    "KOKKU": 3, "TASUDA": 4, "KOPA": 3, "APMAKSAI": 4, "SUMMA": 2, "SUMMA EUR": 3, "IS VISO": 3, "VISO": 2, "MOKETI": 4, "SUMA": 3, "SUMA PLN": 4, "DO ZAPLATY": 4, "RAZEM": 2,
    "I ALT": 3, "AT BETALE": 4, "TIL BETALING": 4, "ATT BETALA": 4, "A BETALE": 4, "YHTEENSA": 3, "MAKSETTAVA": 4, "SUMME": 3, "GESAMT": 3, "GESAMTBETRAG": 4,
    "GESAMTSUMME": 4, "ZU ZAHLEN": 4, "TOTAL TTC": 4, "NET A PAYER": 4, "A PAYER": 4, "TOTAL A PAGAR": 4, "TOTALE COMPLESSIVO": 4, "IMPORTE": 2, "TE BETALEN": 4,
    "CELKEM": 3, "K UHRADE": 4, "SPOLU": 3, "OSSZESEN": 3, "UKUPNO": 3, "TOPLAM": 3,
    "合計": 3, "総合計": 4, "お会計": 4, "總計": 4, "総計": 4, "应付": 4, "應付": 4, "應付金額": 5, "實收": 3, "总计": 4, "合计": 3, "總金額": 4,
}
NOT_TOTALS = [
    "SUBTOTAL", "SUB TOTAL", "SUB-TOTAL", "SOUS-TOTAL", "SOUS TOTAL", "VAHESUMMA", "STARPSUMMA", "TARPINE", "OPODATKOWANA", "DELSUMMA", "VALISUMMA", "ZWISCHENSUMME", "SUBTOTALE",
    "小計", "小计", "KM ", "KAIBEMAKS", "PVN", "PVM", "PTU", "MOMS", "HERAF", "MVA", "ALV", "MWST", "UST", "VAT", "TVA", " HT", "IVA", "BTW", "DPH", "TAX", "税", "稅",
    "TOTAL ITEMS", "ITEMS", "SAVING", "DISCOUNT", "RABAT", "ALLAHINDLUS", "ATLAIDE", "NUOLAIDA", "POINTS", "點數", "折扣", "NETTO", "EXCL",
]
PAID = [
    "CASH", "CARD", "VISA", "MASTERCARD", "CHANGE", "SULARAHA", "TAGASI", "PANGAKAART", "SKAIDRA", "ATLIKUMS", "BANKAS", "GRYNIEJI", "GRAZA", "KORTELE", "GOTOWKA", "RESZTA", "KARTA",
    "KONTANT", "RETUR", "DANKORT", "KORT", "VAXEL", "KATEINEN", "TAKAISIN", "BAR", "RUCKGELD", "GIROCARD", "ESPECES", "RENDU", "CARTE", "現金", "找零", "信用卡", "お預", "お釣", "クレジット",
]
FEES = r"\bFEE\b|GEBYR|SURCHARGE|\bAVGIFT\b|手續費"
CUTS = r"RABAT|\bDISCOUNT|\bSAVINGS?\b|ALLAHINDLUS|\bATL\b|ATLAIDE|NUOLAIDA|\bOPUST|\bREMISE\b|\bNACHLASS|KORTING|\bSCONTO|\bSLEVA|\bALENNUS|折扣|折讓|割引|値引"
TAXES = r"\bTAX\b|\bVAT\b|\bMOMS\b|\bGST\b|\bHST\b|税|稅"
EXTRAS = rf"{FEES}|{TAXES}|\bTIP\b|\bSERVICE\b|服務費"
TIMES = r"\d+(?:[.,]\d+)?\s*[^\W\d]{0,4}\.?\s*[x×*@]\s*\d+(?:[.,]\d+)*"
MONEY = {
    "EUR": r"€|\bEUR\b", "GBP": r"£|\bGBP\b", "PLN": r"\bPLN\b|\bZL\b", "DKK": r"\bDKK\b", "SEK": r"\bSEK\b", "NOK": r"\bNOK\b", "CHF": r"\bCHF\b", "CZK": r"\bCZK\b|\bKC\b",
    "HUF": r"\bHUF\b|\bFT\b", "JPY": r"\bJPY\b|円", "TWD": r"NT\$|\bTWD\b|\bNTD\b", "USD": r"\bUSD\b|\bUS\$", "KRW": r"₩|\bKRW\b", "CNY": r"\bCNY\b|\bRMB\b", "HKD": r"HK\$|\bHKD\b",
    "SGD": r"\bSGD\b", "THB": r"฿|\bTHB\b", "AUD": r"\bAUD\b", "CAD": r"\bCAD\b", "ISK": r"\bISK\b", "TRY": r"₺|\bTRY\b",
}
HINTS = {
    "EUR": r"\bKOKKU\b|\bKAIBEMAKS\b|\bKOPA\b|\bPVN\b|\bPVM\b|\bMOKETI\b|\bYHTEENSA\b|\bALV\b|\bMWST\b|\bTVA\b|\bTTC\b|\bBTW\b",
    "PLN": r"\bPTU\b|PARAGON|SPRZEDAZ|\bNIP\b", "DKK": r"\bI ALT\b|DANKORT|\bHERAF\b|AT BETALE|KOBENHAVN|\bBELOB\b|MOMS AF", "SEK": r"ATT BETALA|\bDELSUMMA\b|[A-Z]GATAN\b|\bVAXEL\b|KVITTO|\bTOTALT\b|\bORG ?NR\b",
    "NOK": r"\bMVA\b|A BETALE", "GBP": r"\bVAT NO\b", "JPY": r"[ぁ-んァ-ヶ]|領収", "TWD": r"統一編號|統編|營業稅|發票|總計|民國|找零|[總應稅]|[台臺][北中南]市|新北市", "CZK": r"\bCELKEM\b|\bDPH\b",
}
AMOUNT = re.compile(r"(?<![\d.,:/#-])(\d{1,3}(?:[., '’]\d{3})+(?:[.,]\d{2})?|\d+[.,] ?\d{2}|\d+)(?![\d:/%]|[.,]\d| ?%|-\d)")
MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
TITLES = r"RECEIPT|INVOICE|KVITTO|KVITTERING|PARAGON|KVIITUNG|CEKS|KVITAS|RECHNUNG|QUITTUNG|BELEG|TICKET|FACTURE|KUITTI|發票|證明聯|收據|領収|レシート|明細|WELCOME|歡迎|TERE TULEMAST|TEL|PHONE|電話|WWW|HTTP|@"


def fold(text):
    text = text.upper().translate(str.maketrans({"Ł": "L", "Ø": "O", "Æ": "AE", "Đ": "D", "ẞ": "SS", "，": ",", "．": ".", "：": ":", "％": "%", "￥": "¥", "＄": "$"}))
    return "".join(c for c in unicodedata.normalize("NFD", text) if not "\u0300" <= c <= "\u036f")


def value(text):
    text = text.replace(" ", "").replace("'", "").replace("’", "")
    cut = max(text.rfind("."), text.rfind(","))
    if cut >= 0 and len(text) - cut == 3:
        return round(int(re.sub(r"\D", "", text)) / 100, 2)
    return float(re.sub(r"\D", "", text))


def amounts(text, whole):
    found = []
    for match in AMOUNT.finditer(text):
        if re.search(r"\d{7}", match[1]):
            continue
        exact = re.search(r"[.,] ?\d{2}$", match[1])
        if exact or whole or re.search(r"[€£¥$]\s*$", text[:match.start()]) or re.match(r"\s*(€|KR\b|ZL\b|EUR\b|,-)", text[match.end():]):
            found.append(value(match[1]))
    return found


def find_currency(text):
    votes = {code: 3 * len(re.findall(pattern, text)) for code, pattern in MONEY.items()}
    for code, pattern in HINTS.items():
        votes[code] = votes.get(code, 0) + len(set(re.findall(pattern, text)))
    if "¥" in text:
        votes["JPY" if votes["JPY"] else "CNY"] += 2
    best = max(votes, key=votes.get)
    return best if votes[best] else None


def has(words, text):
    squeezed = text.replace(" ", "")
    return any(w in (text if w.isascii() else squeezed) for w in words)


def weight(text):
    if has(NOT_TOTALS, f"{text} "):
        return 0
    squeezed = text.replace(" ", "")
    return max((score for word, score in TOTALS.items() if (re.search(rf"\b{word.replace(' ', ' ?')}\b", text) if word.isascii() else word in squeezed)), default=0)


def find_total(rows, whole):
    best, above = None, []
    for i, text in enumerate(rows):
        score, here = weight(text), amounts(text, whole)
        if score and not here and i + 1 < len(rows) and not re.search(r"[^\W\d_]{4}", rows[i + 1]):
            here = amounts(rows[i + 1], whole)
        if score and here and here[-1] > 0:
            total = here[-1]
            proof = sum(round(sum(above[n:]), 2) == total for n in range(max(0, len(above) - 60), len(above) - 1)) > 0
            repeated = sum(total in amounts(other, whole) for other in rows) > 1
            candidate = (score + 3 * proof + repeated, total, proof or repeated)
            if not best or candidate[:2] > best[:2]:
                best = candidate
        elif here and not has(NOT_TOTALS, f"{text} ") and not has(PAID, text):
            above.append(here[-1])
    if best:
        for text in rows:
            for fee in amounts(text, whole) if re.search(FEES, text) else []:
                paid = round(best[1] + fee, 2)
                if fee > 0 and any(paid in amounts(other, whole) for other in rows):
                    return paid, True
        return best[1], bool(best[2])
    return (max(above, key=lambda v: (above.count(v) > 1, v)), False) if above else (None, False)


def named(words, text):
    return any(re.search(rf"(?<!\w){re.escape(w.strip())}(?!\w)", text) if w.isascii() else w in text.replace(" ", "") for w in words)


def price_at_end(text, whole):
    text = re.sub(r"(?:(?<=\s)|^)[-−–]\s?(?=[€£¥$]?\s?\d)", "~", text.translate(str.maketrans("，．：￥＄", ",.:¥$")))
    spots = [m for m in AMOUNT.finditer(text) if (whole or re.search(r"[.,] ?\d{2}$", m[1])) and not re.search(r"\d{7}", m[1])]
    if not spots:
        return text, None, False
    cut = next((m for m in spots if text[:m.start()].rstrip("€£¥$ ").endswith("~")), None)
    last = cut or spots[-1]
    tail = text[last.end():]
    if not cut and (re.search(r"\d", tail) or len(re.findall(r"[^\W\d_]", tail)) > 3):
        return text, None, False
    return text[:last.start()].rstrip("€£¥$~ "), round(value(last[1]) * 100), bool(cut) or bool(re.match(r"\s?[-−–]", tail))


def tidy(name):
    name = re.sub(rf"\s+{TIMES}.*$", "", name)
    name = re.sub(r"(?:\s+\d+(?:\s*[^\W\d]{1,3}\.?)?)?\s+[€£¥$]?\d+[.,]\d{2}(?:\s*[^\W\d]{1,4})?\s*$", "", name)
    return re.sub(r"\s{2,}", " ", name).strip(" *-=.,:~")[:80]


def find_items(rows, total, whole):
    items, waiting = [], ""
    for text in rows:
        plain = fold(text)
        if weight(plain) and amounts(plain, whole):
            break
        name, price, minus = price_at_end(text, whole)
        if price and weight(fold(waiting)) and not re.search(r"[^\W\d_]{2}", name):
            break
        if price is None:
            waiting = text if re.search(r"[^\W\d_]{2}", text) else waiting
            continue
        if items and price == sum(i["amount"] for i in items) == round((total or 0) * 100):
            break
        cut = minus or re.search(CUTS, plain)
        if not cut and (named(NOT_TOTALS, plain) or "IETAUPIJUM" in plain):
            continue
        if cut:
            if items and not re.search(r"I ALT|TOTAL", plain) and price <= items[-1]["amount"]:
                items[-1]["amount"] -= price
                items[-1]["discount"] = items[-1].get("discount", 0) + price
            else:
                items.append({"name": tidy(name) or "Discount", "amount": -price})
        elif re.fullmatch(rf"\s*(?:{TIMES}[^\d]*)?", name):
            items.append({"name": tidy(waiting) or "Item", "amount": price})
        elif re.search(r"[^\W\d_]", name):
            items.append({"name": tidy(name) or "Item", "amount": price})
        waiting = ""
    if total:
        items = add_up(items, round(total * 100), rows, whole)
    return [{k: v / 100 if k != "name" else v for k, v in item.items()} for item in items]


def add_up(items, total, rows, whole):
    extras = []
    for text in rows:
        name, price, _ = price_at_end(text, whole)
        if price and re.search(EXTRAS, fold(text)) and price not in [e["amount"] for e in extras]:
            extras.append({"name": tidy(name) or "Fee", "amount": price})
    missing = total - sum(i["amount"] for i in items)
    for n in range(3):
        for some in combinations([e for e in extras if e not in items], n):
            if sum(e["amount"] for e in some) == missing:
                return [*items, *some]
    for start in (1, 2):
        if sum(i["amount"] for i in items[start:]) == total:
            return items[start:]
    return items


def real_day(year, month, day, today):
    try:
        found = date(int(year) + (2000 if int(year) < 100 else 0), int(month), int(day))
    except ValueError:
        return None
    return found if today - timedelta(days=1100) <= found <= today + timedelta(days=1) else None


def days(text, american, today):
    for y, m, d in re.findall(r"(?<!\d)(\d{4})\s?[-./年]\s?(\d{1,2})\s?[-./月]\s?(\d{1,2})(?!\d)", text):
        yield real_day(y, m, d, today)
    for y, m, d in re.findall(r"(?<!\d)(1\d\d)\s?[-./年]\s?(\d{1,2})\s?[-./月]\s?(\d{1,2})(?!\d)", text):
        yield real_day(int(y) + 1911, m, d, today)
    for a, b, y in re.findall(r"(?<!\d)(\d{1,2})\s?[-./]\s?(\d{1,2})\s?[-./]\s?(\d{4}|\d{2})(?!\d)", text):
        yield real_day(y, a, b, today) if american else real_day(y, b, a, today)
        yield real_day(a, b, y, today) if len(y) == 2 else None
    for d, m, y in re.findall(r"(?<!\d)(\d{2}) (\d{2}) (20\d{2}(?!\d)|\d{2}(?= +\d{2}:\d{2}))", text):
        yield real_day(y, m, d, today)
    for d, m, y in re.findall(r"(?<!\d)(\d{1,2})[ .-]*(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*[ .,-]*(\d{4}|\d{2})(?!\d)", text):
        yield real_day(y, MONTHS[m], d, today)


def find_when(rows, american, today):
    clock = r"(?<![\d:.,])([01]?\d|2[0-3])\s?:\s?([0-5]\d)(?!\d)"
    rows = [re.sub(r"(\d{2,4}[-./]\d{2}[-./](?:20\d{2}|\d{2}))(?=\d{2}:\d{2})", r"\1 ", text) for text in rows]
    for i, text in enumerate(rows):
        day = next((d for d in days(text, american, today) if d), None)
        if day:
            near = next((m for t in (text, *rows[i + 1:i + 2], *rows[max(0, i - 1):i], *rows) if (m := re.search(clock, t))), None)
            return day.isoformat(), f"{int(near[1]):02}:{near[2]}" if near else None
    return None, None


def find_shop(rows):
    for text in rows[:8]:
        letters = sum(c.isalpha() for c in text)
        if letters >= 2 and letters > 0.55 * len(text.replace(" ", "")) and not re.search(TITLES, fold(text)) and not (weight(fold(text)) and amounts(fold(text), True)):
            return text[:80].strip(" *-=.,:")
    return None


def understand(rows, today=None):
    today = today or date.today()
    plain = [fold(text) for text in rows]
    currency = find_currency("\n".join(plain))
    asian = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", "".join(rows))) > 5
    whole = currency in WHOLE or not currency and asian
    total, sure = find_total(plain, whole)
    items = find_items(rows, total, whole)
    sure = sure or bool(total and items) and round(sum(i["amount"] for i in items), 2) == total
    day, clock = find_when(plain, currency == "USD", today)
    return {"shop": find_shop(rows), "amount": total, "currency": currency, "date": day, "time": clock, "sure": sure, "items": items}


def read_invoice(codes):
    left = next((c for c in codes if re.match(rb"[A-Z]{2}\d{8}\d{7}.{4}[0-9A-Fa-f]{16}\d{16}", c)), None)
    if not left:
        return None
    head = left[:77].decode("ascii", "ignore")
    total = int(head[29:37], 16)
    if not total:
        return None
    try:
        day = date(int(head[10:13]) + 1911, int(head[13:15]), int(head[15:17])).isoformat()
    except ValueError:
        return None
    return {"number": head[:10], "amount": float(total), "currency": "TWD", "date": day, "items": read_items(left[77:], codes)}


def read_items(rest, codes):
    parts = rest.split(b":", 5)
    if len(parts) < 6 or parts[4] not in (b"0", b"1", b"2"):
        return []
    more = next((c[2:] for c in codes if c.startswith(b"**")), b"")
    try:
        body = parts[5].strip() + more.strip()
        if parts[4] == b"2":
            body = base64.b64decode(body)
        fields = body.decode("big5" if parts[4] == b"0" else "utf-8").split(":")
    except ValueError:
        return []
    found = []
    for name, count, price in zip(fields[::3], fields[1::3], fields[2::3]):
        try:
            found.append({"name": name.strip()[:80], "amount": round(float(count) * float(price), 2)})
        except ValueError:
            return []
    return found[: int(parts[2]) if parts[2].isdigit() else 0]


def read(photo):
    import zxingcpp
    from PIL import Image, ImageOps

    from . import ocr

    Image.MAX_IMAGE_PIXELS = 30_000_000
    image = Image.open(io.BytesIO(photo), formats=("JPEG", "PNG", "WEBP"))
    if image.width * image.height > Image.MAX_IMAGE_PIXELS:
        raise ValueError("The photo is too large")
    image.draft("RGB", (LONG_SIDE, LONG_SIDE))
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((LONG_SIDE, LONG_SIDE))
    codes = [c.bytes for c in zxingcpp.read_barcodes(image.convert("L"), formats=zxingcpp.BarcodeFormat.QRCode)]
    rows = ["  ".join(w["text"] for w in row) for row in ocr.join_rows(ocr.drop_background([w for w in ocr.read_lines(image) if w["sure"] > 0.6]))]
    found = understand(rows)
    invoice = read_invoice(codes)
    if invoice:
        found |= {k: invoice[k] for k in ("amount", "currency", "date")} | {"sure": True, "number": invoice["number"]}
        if invoice["items"] and round(sum(i["amount"] for i in invoice["items"]), 2) == invoice["amount"]:
            found["items"] = invoice["items"]
    return found


def main():
    photo = sys.stdin.buffer.read()
    os.nice(10)
    try:
        with open("/proc/self/oom_score_adj", "w") as file:
            file.write("1000")
    except OSError:
        pass
    print(json.dumps(read(photo), ensure_ascii=False))


if __name__ == "__main__":
    main()
