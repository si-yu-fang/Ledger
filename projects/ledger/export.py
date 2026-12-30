import csv
import io
import json
import re
from datetime import datetime, timezone

from .models import cents
from .receipt import FEES, fold
from .times import offset


def read_detail(found):
    items = [{"name": i["name"], "amount": i["amount"]} for i in found.get("items") or []]
    fees = [i["amount"] for i in items if re.search(FEES, fold(i["name"]))]
    total = found.get("amount") or (round(sum(i["amount"] for i in items), 2) if items else None)
    return {
        "items": [i for i in items if not re.search(FEES, fold(i["name"]))], "card_fee": round(sum(fees), 2) if fees else None,
        "total": total, "currency": found.get("currency")}


def moment(ms):
    return ms and datetime.fromtimestamp(ms / 1000, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def record(book, e):
    shift, r = offset(e["local_time"], e["local_tz"]), e["receipt"]
    same = r and r["total"] is not None and r["currency"] in (None, e["currency"])
    return {
        "when": f"{e['local_tz'].rpartition('/')[2].replace('_', ' ')} UTC{shift} {e['local_time'].replace('T', ' ')}",
        "time": e["local_time"] + shift,
        "place": e["local_tz"],
        "id": e["id"],
        "name": e["name"],
        "who": {m["name"]: {
            "paid": e["payers"].get(m["id"], 0) if e["payers"] else e["amount"] if m["id"] == e["paid_by"] else 0,
            "share": e["shares"].get(m["id"], 0) if e["shares"] else 1} for m in book["members"]},
        "category": e["category"],
        "price": e["amount"],
        "currency": e["currency"],
        "exchange_target_currency": book["settle_currency"],
        "exchange_rate": e["rate"],
        "rate_source": e["rate_source"],
        "converted": cents(e["amount"] * e["rate"]) / 100,
        "receipt": r and {k: r[k] for k in ("state", "items", "card_fee", "total", "currency")} | {"difference": round(r["total"] - e["amount"], 2) if same else None},
        "link": r and r["link"],
        "reference": e["reference"],
        "created_at": moment(e["created_at"]),
        "updated_at": moment(e["updated_at"]),
        "updated_by": next((m["name"] for m in book["members"] if m["email"] == e["updated_by"]), e["updated_by"])}


def records(book):
    return [record(book, e) for e in reversed(book["expenses"])]


def flat(row):
    out = {}
    for key, value in row.items():
        if key == "who":
            for name, part in value.items():
                out |= {f"{name} paid": part["paid"], f"{name} share": part["share"]}
        elif key == "receipt":
            r = value or {}
            out |= {
                "receipt_state": r.get("state"), "receipt_items": "; ".join(f"{i['name']} {i['amount']:.2f}" for i in r.get("items", [])),
                "card_fee": r.get("card_fee"), "receipt_total": r.get("total"), "receipt_currency": r.get("currency"), "difference": r.get("difference")}
        else:
            out[key] = value
    return out


def safe(value):
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def to_csv(rows):
    out = io.StringIO()
    if rows:
        table = [flat(row) for row in rows]
        write = csv.writer(out)
        write.writerow(map(safe, table[0]))
        write.writerows([safe(v) for v in row.values()] for row in table)
    return out.getvalue()


def to_json(rows):
    return json.dumps(rows, ensure_ascii=False)
