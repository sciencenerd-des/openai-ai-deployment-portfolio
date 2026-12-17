"""Build only the fictional images shipped with the invoice QA suite (Pillow + Noto)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFilter, ImageFont, features

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evals" / "invoice_qa"
FONT_DIR = Path("/usr/share/fonts/truetype/noto")
LABELS = {
    "en": ["GST TAX INVOICE", "SALES RECEIPT", "Invoice no.", "Date", "Supplier", "Supplier GSTIN",
           "Item / service", "HSN/SAC", "Qty", "Rate", "Amount", "Subtotal", "Total tax", "Grand total"],
    "hi": ["जीएसटी कर चालान", "बिक्री रसीद", "चालान संख्या", "दिनांक", "आपूर्तिकर्ता", "आपूर्तिकर्ता GSTIN",
           "वस्तु / सेवा", "एचएसएन", "मात्रा", "दर", "राशि", "उप योग", "कुल कर", "कुल राशि"],
}


def font(size: int, lang: str, weight: str = "Regular"):
    script = "Devanagari" if lang == "hi" else ""
    return ImageFont.truetype(str(FONT_DIR / f"NotoSans{script}-{weight}.ttf"), size)


def render(case: dict, order: int) -> Image.Image:
    f = case["fields"]
    lang = f["detected_language"]
    (title, receipt, invoice, date, vendor, gstin, item, hsn, qty, rate, amount,
     subtotal, tax, total) = LABELS[lang]
    width = 1000
    image = Image.new("RGB", (width, 820), "#fffefa" if order % 2 else "#ffffff")
    draw = ImageDraw.Draw(image)
    accent = ["#133647", "#254535", "#40362e", "#263d5c", "#50372d"][order]
    pad = 54
    regular, small, bold = font(26, lang), font(22, lang), font(31, lang, "Bold")

    def write(x, y, value, face=regular, *, anchor=None, color="#18242a"):
        text = str(value)
        if lang == "en":
            draw.text((x, y), text, font=face, anchor=anchor, fill=color)
            return
        # This distribution's Devanagari font lacks Latin glyphs. Shape each
        # Devanagari run, and select the matching Latin face for GSTINs and IDs.
        latin = font(face.size, "en", "Bold" if "Bold" in face.path else "Regular")
        runs = [(run, face if re.search(r"[\u0900-\u097f]", run) else latin) for run in
                re.findall(r"[\u0900-\u097f][\u0900-\u097f ]*|[^\u0900-\u097f]+", text)]
        if anchor == "rm":
            x -= sum(draw.textlength(run, font=run_face) for run, run_face in runs)
        baseline = y + face.size * (0.36 if anchor else 1.05)
        for run, run_face in runs:
            draw.text((x, baseline), run, font=run_face, anchor="ls", fill=color)
            x += draw.textlength(run, font=run_face)

    def money(v):
        return f"{v:,.2f}"

    draw.rectangle((0, 0, width, 130), fill=accent)
    write(pad, 25, title if f["document_type"] == "tax_invoice" else receipt,
          font(42, lang, "Bold"), color="#ffffff")
    write(pad, 83, "SYNTHETIC QA  /  NOT A TAX DOCUMENT", small, color="#ffffff")
    write(pad, 158, vendor, small, color=accent)
    write(pad, 190, f["supplier_name"], bold)
    if f["supplier_gstin"]:
        write(pad, 244, f'{gstin}: {f["supplier_gstin"]}', small)
    write(670, 171, f'{invoice}: {f["invoice_number"]}', small)
    write(670, 222, f'{date}: {case["printed_date"]}', small)

    positions = [pad + 15, 530, 665, 782, 930]
    draw.rectangle((pad, 318, 949, 377), fill="#edf0ee")
    for i, label in enumerate((item, hsn, qty, rate, amount)):
        write(positions[i], 350, label, small, anchor="lm" if i == 0 else "rm")
    for index in range(case["line_count"]):
        p = f"line_items.{index}."
        y = 418 + index * 54
        values = [f[p + "description"], f[p + "hsn_sac"], f[p + "quantity"],
                  money(f[p + "unit_price"]), money(f[p + "amount"])]
        for i, value in enumerate(values):
            write(positions[i], y, value if value is not None else "—",
                  small, anchor="lm" if i == 0 else "rm")
        draw.line((pad, y + 25, 949, y + 25), fill="#d6dcd6", width=2)
    lines = [(subtotal, "subtotal"),
             *((n.upper(), "tax_breakup." + n) for n in ("cgst", "sgst", "igst")
               if "tax_breakup." + n in f),
             (tax, "total_tax"), (total, "grand_total")]
    for j, (label, key) in enumerate(lines):
        y = 539 + j * 47
        if key == "grand_total":
            draw.rectangle((560, y - 22, 949, y + 26), fill="#edf0ee")
        write(582, y, label, small, anchor="lm")
        write(930, y, "INR " + money(f[key]), small, anchor="rm")
    write(pad, 773, "BharatDoc fixture  /  Fictional trading details", small, color=accent)

    if case["layout"] == "skewed scan":
        image = image.rotate(2.8, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="#e1e4e1")
    elif case["layout"] == "small grayscale scan":
        image = image.convert("L").resize((750, 615), Image.Resampling.LANCZOS).filter(
            ImageFilter.GaussianBlur(0.35)
        )
    return image


def main() -> None:
    if not features.check("raqm"):
        raise SystemExit("Pillow must have libraqm to render Devanagari correctly.")
    manifest = OUT / "cases.json"
    cases = json.loads(manifest.read_text(encoding="utf-8"))
    for order, case in enumerate(cases):
        path = OUT / (case["id"] + ".png")
        render(case, order).save(path, format="PNG", optimize=True)
        case["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
