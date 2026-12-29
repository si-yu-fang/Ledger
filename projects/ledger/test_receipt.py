import io
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import zxingcpp
from PIL import Image, ImageDraw, ImageFont

from projects.ledger import ocr, receipt

TODAY = date(2026, 12, 29)
ROOT = Path(__file__).resolve().parents[2]
HEAD = b"AB112233441020523999900000144000001540000000001234567ydXZt4LAN1UHN/j1juVcRA==:**********:3:3:"

RECEIPTS = {
    "latvia": ("""SIA RIMI LATVIA
A. Deglava iela 161, Rīga
PVN maks. kods LV40003053029
Čeks 123/456
Piens Limbažu 2,5% 1L
1 gab x 1,29 EUR  1,29 A
Rudzu maize  2,15 A
Atl. -0,40  Gala cena 1,75
Tavs ietaupījums  0,40
KOPĀ:  3,04 EUR
Bankas karte  3,04
Nodoklis  Ar PVN  Bez PVN  PVN summa
A=21,00%  3,04  2,51  0,53
LAIKS 18:42:07  DATUMS 2025-09-05""", 3.04, "EUR", "2025-09-05", "18:42", "SIA RIMI LATVIA"),
    "lithuania": ("""MAXIMA LT, UAB
Savanorių pr. 247, Kaunas
PVM mokėtojo kodas LT230335113
Kvitas 55/120
Duona  1,89 A
Šaltibarščiai  4,50 A
Nuolaida  -0,50 A
Suma  5,89
PVM 21,00 %  1,02
Mokėti  5,89
Mokėta (Banko kortelė)  5,89
2025-09-08 12:15:33""", 5.89, "EUR", "2025-09-08", "12:15", "MAXIMA LT, UAB"),
    "estonia": ("""Selver AS
Pärnu mnt 238, Tallinn
KVIITUNG 0021
Nimetus  Kogus  Hind  Summa
Leib  1 tk  1,85  1,85
Kohuke  4 tk  0,65  2,60
Vahesumma  4,45
KM 24%  0,86
KOKKU (EUR)  4,45
Sularaha  10,00
Tagasi  5,55
12.09.2025 09:03""", 4.45, "EUR", "2025-09-12", "09:03", "Selver AS"),
    "poland": ("""Biedronka "Codziennie niskie ceny"
JERONIMO MARTINS POLSKA S.A.
NIP 779-10-11-327
2025-09-01  nr wydr.104552
PARAGON FISKALNY
Masło Extra 200g A  2 x7,49  14,98A
Chleb żytni C  1 x4,29  4,29C
OPUST Chleb  -0,30C
Sprzedaż opodatkowana A  14,98
PTU A 23%  2,80
SUMA PTU  3,02
SUMA PLN  18,97
Karta płatnicza  18,97 PLN
#Kasa 4  20:11""", 18.97, "PLN", "2025-09-01", "20:11", "Biedronka \"Codziennie niskie ceny\""),
    "denmark": ("""FØTEX
Vesterbrogade 74-76
MÆLK 1,5%  12,95
SMØR 200 G  24,95
RABAT I ALT  5,00
TOTAL  32,90
HERAF MOMS  6,58
Dankort  32,90
Dato 03-09-25  Kl. 17:22""", 32.90, "DKK", "2025-09-03", "17:22", "FØTEX"),
    "sweden": ("""ICA Kvantum Södermalm
Org nr 556123-4567
Mjölk  15,90
Kanelbullar 2st*25,00  50,00
Totalt  65,90 SEK
Moms%  Moms  Netto  Brutto
12,00  7,06  58,84  65,90
Kontokort  65,90
2025-08-30 11:05""", 65.90, "SEK", "2025-08-30", "11:05", "ICA Kvantum Södermalm"),
    "germany": ("""REWE Markt GmbH
Alexanderplatz 1, 10178 Berlin
UID Nr.: DE812706034
EUR
BIO MILCH  1,29 B
PFAND 0,25 EURO  0,25 A
KAESE GOUDA  3,49 B
SUMME EUR  5,03
Geg. Mastercard EUR  5,03
Steuer %  Netto  Steuer  Brutto
B= 7,0%  4,47  0,31  4,78
Gesamtbetrag  4,68  0,35  5,03
29.08.2025 19:45""", 5.03, "EUR", "2025-08-29", "19:45", "REWE Markt GmbH"),
    "britain": ("""THE CROWN INN
12 High Street, York
VAT No 123 4567 89
2 x Fish & Chips  £31.00
1 x Pale Ale  £5.80
Subtotal  £36.80
Service 12.5%  £4.60
TOTAL  £41.40
YOUR SAVINGS TOTAL  £2.00
CASH  £50.00
CHANGE DUE  £8.60
05/09/2025 21:10""", 41.40, "GBP", "2025-09-05", "21:10", "THE CROWN INN"),
    "france": ("""BOULANGERIE PAUL
12 rue de Rivoli 75001 Paris
Baguette  1,30 €
2 Croissant  2,80 €
TOTAL HT  3,89 €
TVA 5,5%  0,21 €
TOTAL TTC  4,10 €
Carte bancaire  4,10 €
Le 07/09/2025 à 08:14""", 4.10, "EUR", "2025-09-07", "08:14", "BOULANGERIE PAUL"),
    "japan": ("""セブン-イレブン 渋谷店
東京都渋谷区道玄坂1-2-3
電話:03-1234-5678
2025年 9月 5日(金) 18:42
領収書
おにぎり 鮭  ¥160
緑茶  ¥148
小計(税抜8%)  ¥308
消費税等(8%)  ¥24
合計  ¥332
(税率 8%対象  ¥332)
お預り  ¥1,000
お釣  ¥668""", 332, "JPY", "2025-09-05", "18:42", "セブン-イレブン 渋谷店"),
    "taiwan": ("""鼎泰豐 信義店
統一編號 12345678
電話 02-2321-8928
114年09月05日 12:30
小籠包 x2  500
蝦仁炒飯  $ 320
小計  820
服務費 10%  82
總計  $ 902
現金  1,000
找零  98""", 902, "TWD", "2025-09-05", "12:30", "鼎泰豐 信義店"),
    "united states": ("""JOE'S PIZZA
7 Carmine St, New York NY
09/05/2025 07:32
2 Slice  $7.00
Subtotal  $7.00
Tax  $0.62
Total  $7.62
USD""", 7.62, "USD", "2025-09-05", "07:32", "JOE'S PIZZA"),
}


@pytest.mark.parametrize("country", RECEIPTS)
def test_receipts_from_many_countries(country):
    text, amount, currency, day, clock, shop = RECEIPTS[country]
    found = receipt.understand(text.splitlines(), TODAY)
    assert {k: found[k] for k in ("amount", "currency", "date", "time", "shop")} == {"amount": amount, "currency": currency, "date": day, "time": clock, "shop": shop}


FOTEX = """fotex
F0TEX AARHUS14 05 2026
PASTA 5 STK MIX  15,00
KYLLING STYKKER 350G  49,95
RABAT  9,95-
TORSKEFILET BBQ
2 × 12,00  24,00
OST SKIVER  31,50
RABAT  11,50-
SNEGLE KANEL  28,00
RABAT  8,00
GULERØDDER  14,95
GRØD M. HAVRE  12,00
KAFFE C.NOIR  89,00
RABAT  30,00-
OLIVENOLIE  95,25
RABAT  35,25-
TOTAL  264,95
CARD FEE  4,17
DANKORT  269.12
MOMS UDGOR  53,82"""


@pytest.mark.parametrize("country", RECEIPTS)
def test_the_items_add_up_to_the_total(country):
    text, amount, *_ = RECEIPTS[country]
    found = receipt.understand(text.splitlines(), TODAY)
    assert round(sum(i["amount"] for i in found["items"]), 2) == amount and found["sure"]


def test_discounts_amounts_on_the_next_line_and_the_card_fee():
    items = receipt.understand(FOTEX.splitlines(), TODAY)["items"]
    assert [(i["name"], i["amount"], i.get("discount")) for i in items] == [
        ("PASTA 5 STK MIX", 15, None), ("KYLLING STYKKER 350G", 40, 9.95), ("TORSKEFILET BBQ", 24, None), ("OST SKIVER", 20, 11.5), ("SNEGLE KANEL", 20, 8),
        ("GULERØDDER", 14.95, None), ("GRØD M. HAVRE", 12, None), ("KAFFE C.NOIR", 59, 30), ("OLIVENOLIE", 60, 35.25), ("CARD FEE", 4.17, None)]


def test_a_missing_line_is_not_hidden():
    rows = [r for r in FOTEX.splitlines() if "GRØD" not in r]
    found = receipt.understand(rows, TODAY)
    assert found["amount"] == 269.12 and round(sum(i["amount"] for i in found["items"]), 2) == 252.95


@pytest.mark.parametrize("text, amount, sure", [
    ("Coffee  3,00 €\nCake  4,00 €\nTOTAL  7,00 €", 7, True),
    ("Coffee  3,00 €\nCake  4,00 €\nTOTAL  9,00 €", 9, False),
    ("Taxi\n12,00 €\n3,00 €", 12, False),
    ("TOTAL\n1 234,50 €", 1234.5, False),
    ("TOTAL  1.234,50 €\nVISA  1.234,50 €", 1234.5, True),
    ("Thank you", None, False),
])
def test_an_unproven_amount_is_marked(text, amount, sure):
    found = receipt.understand(text.splitlines(), TODAY)
    assert (found["amount"], found["sure"]) == (amount, sure)


@pytest.mark.parametrize("text, day", [
    ("5 Sep 2025", "2025-09-05"), ("05.09.25", "2025-09-05"), ("2025/9/5", "2025-09-05"), ("114-09-05", "2025-09-05"),
    ("31.02.2025", None), ("05.09.2035", None), ("05.09.1999", None), ("Tel 12-34-56", None),
])
def test_dates(text, day):
    assert receipt.understand([text], TODAY)["date"] == day


@pytest.mark.parametrize("text", ["2025-09-0518:42", "05.09.202518:42", "05.09.2518:42:07", "2025/09/05 18:42"])
def test_date_and_time_without_a_space(text):
    found = receipt.understand([text], TODAY)
    assert (found["date"], found["time"]) == ("2025-09-05", "18:42")


@pytest.mark.parametrize("codes", [
    [HEAD + "0:乾電池:1:105:".encode("big5"), "**口罩:1:210:牛奶:1:25".encode("big5")],
    [HEAD + "1:乾電池:1:105:".encode(), "**口罩:1:210:牛奶:1:25".encode()],
    [b"**OjE6MTA1OuWPo+e9qToxOjIxMDrniZvlpbY6MToyNQ==", HEAD + b"2:5Lm+6Zu75rGg"],
])
def test_official_taiwanese_examples(codes):
    items = [{"name": "乾電池", "amount": 105}, {"name": "口罩", "amount": 210}, {"name": "牛奶", "amount": 25}]
    assert receipt.read_invoice(codes) == {"number": "AB11223344", "amount": 340, "currency": "TWD", "date": "2013-05-23", "items": items}


@pytest.mark.parametrize("rows, shop, amount, day, clock", [
    (["Netto", "SNACK  14,00", "RABAT  2,00-", "TOTAL  88,00", "CARD FEE  1,39", "BETALINGSKORT  89,39", "MOMS UDGOR  17,88", "100 200 30 08 05 26 18:20", "2026-05-08 18:21", "DKK  88,00", "Gebyr  1,39", "Total  89,39"],
     "Netto", 89.39, "2026-05-08", "18:20"),
    (["fotex", "F0TEX AARHUS14 05 2026", "TOTAL  264,95", "CARD FEE  4,17", "DANKORT  269.12", "MOMS NR: 12 34 56 78", "1000  20  300  4  10:41", "2026-05-14 10:42", "DKK  264,95", "Gebyr  4,17", "Total  269.12"],
     "fotex", 269.12, "2026-05-14", "10:41"),
])
def test_a_card_fee_is_part_of_what_was_paid(rows, shop, amount, day, clock):
    found = receipt.understand(rows, date(2026, 12, 29))
    assert [found[k] for k in ("shop", "amount", "currency", "date", "time", "sure")] == [shop, amount, "DKK", day, clock, True]


def test_a_fee_counts_only_when_the_sum_is_printed():
    assert receipt.understand(["Cafe", "TOTAL 20,00 EUR", "CARD FEE 1,00", "CARD 20,00"], TODAY)["amount"] == 20


def test_text_beside_the_receipt_is_left_out():
    word = lambda text, x, wide, y: {"text": text, "x": x, "wide": wide, "y": y, "height": 10}
    receipt_words = [word("Corner cafe and bakery", 300, 200, 0), word("Coffee", 230, 40, 20), word("3,50", 390, 20, 20)]
    assert ocr.drop_background([*receipt_words, word("Payment sign", 60, 100, 0)]) == sorted(receipt_words, key=lambda w: w["x"] - w["wide"] / 2)
    apart = [word("Coffee", 230, 40, 20), word("3,50", 390, 20, 20)]
    assert ocr.drop_background(apart) == apart
    assert ocr.drop_background([]) == []


@pytest.mark.parametrize("lean", [-3, 0, 3])
def test_upright_lines_are_seen_as_upright(lean):
    import numpy as np
    picture = Image.new("L", (400, 400))
    draw = ImageDraw.Draw(picture)
    for i in range(12):
        slant = lean + (i % 2 * 2 - 1)
        draw.line((20 + i * 30, 60, 20 + i * 30 + slant, 340), fill=255, width=8)
    lines = ocr.find_lines(np.asarray(picture) / 255.0)
    assert len(lines) == 12 and all(abs(across[0]) < 0.2 for *_, across, _, _ in lines)


def test_the_total_is_not_taken_for_the_shop():
    assert receipt.understand(["12,00 PLN", "SUMA PLN 12,00"], TODAY)["shop"] is None
    assert receipt.understand(["TOTAL Station Riga", "TOTAL 12,00 EUR"], TODAY)["shop"] == "TOTAL Station Riga"


def test_other_and_damaged_codes():
    assert receipt.read_invoice([b"https://example.com"]) is None
    assert receipt.read_invoice([HEAD.replace(b"1020523", b"1021323")]) is None
    assert receipt.read_invoice([HEAD[:77]])["items"] == []
    assert receipt.read_invoice([HEAD + b"2:%%%"])["items"] == []


def photo(lines, code=None, turn=0, kind="JPEG"):
    image = Image.new("RGB", (900, 200 + 70 * len(lines) + (420 if code else 0)), (90, 85, 80))
    draw, font = ImageDraw.Draw(image), ImageFont.load_default(34)
    draw.rectangle((60, 40, 840, image.height - 40), fill=(245, 243, 238))
    for i, (left, right) in enumerate(lines):
        draw.text((100, 80 + 70 * i), left, fill=(40, 40, 40), font=font)
        draw.text((800 - draw.textlength(right, font=font), 80 + 70 * i), right, fill=(40, 40, 40), font=font)
    if code:
        square = Image.fromarray(zxingcpp.create_barcode(code, zxingcpp.BarcodeFormat.QRCode, ec_level="L").to_image()).convert("RGB")
        image.paste(square.resize((360, 360), Image.Resampling.NEAREST), (100, image.height - 440))
    file = io.BytesIO()
    image.rotate(turn, expand=True, fillcolor=(90, 85, 80)).save(file, kind)
    return file.getvalue()


CAFE = [("CORNER CAFE", ""), ("2026-12-20 14:05", ""), ("Flat white", "3.50"), ("Banana bread", "4.25"), ("Subtotal", "7.75"), ("TOTAL EUR", "7.75"), ("Card", "7.75")]


@pytest.mark.parametrize("turn", [0, 5, -6, 90, 180, 270])
def test_reading_a_photo_at_any_angle(turn):
    found = receipt.read(photo(CAFE, turn=turn))
    assert found == {"shop": "CORNER CAFE", "amount": 7.75, "currency": "EUR", "date": "2026-12-20", "time": "14:05", "sure": True, "items": [{"name": "Flat white", "amount": 3.5}, {"name": "Banana bread", "amount": 4.25}]}


def test_the_code_beats_the_printed_text():
    found = receipt.read(photo([("SHOP", ""), ("TOTAL", "999")], (HEAD + b"1:Battery:1:105:").decode()))
    assert (found["amount"], found["currency"], found["date"], found["sure"], found["number"]) == (340, "TWD", "2013-05-23", True, "AB11223344")


def test_an_empty_photo_gives_nothing():
    assert receipt.read(photo([])) == {"shop": None, "amount": None, "currency": None, "date": None, "time": None, "sure": False, "items": []}


@pytest.mark.parametrize("data", [b"", b"not a photo", photo(CAFE)[:2000], photo(CAFE, kind="GIF")])
def test_files_that_are_not_photos(data):
    with pytest.raises(Exception):
        receipt.read(data)


def test_huge_pictures_are_refused():
    file = io.BytesIO()
    Image.new("L", (8000, 8000)).save(file, "PNG")
    with pytest.raises(Exception, match="too large|exceeds"):
        receipt.read(file.getvalue())


def test_reading_stays_small():
    lines = [(f"Item number {i}", f"{i}.50") for i in range(30)]
    script = "import resource, sys; from projects.ledger import receipt; receipt.main(); print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, file=sys.stderr)"
    result = subprocess.run([sys.executable, "-c", script], input=photo(lines), capture_output=True, cwd=ROOT, check=True)
    size = int(result.stderr.split()[-1]) / (1_000_000 if sys.platform == "darwin" else 1000)
    assert size < 260, size


def test_nothing_is_reported_to_the_maker_of_the_library():
    script = "import os, sys; from projects.ledger import ocr; print(os.environ['ORT_DISABLE_TELEMETRY'])"
    assert subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, cwd=ROOT, check=True, env={}).stdout.strip() == "1"
    code = (ROOT / "projects/ledger/ocr.py").read_text()
    assert code.index("ORT_DISABLE_TELEMETRY") < code.index("import onnxruntime")


def test_the_models_are_small():
    assert sum(file.stat().st_size for file in ocr.MODELS.iterdir()) < 40_000_000
