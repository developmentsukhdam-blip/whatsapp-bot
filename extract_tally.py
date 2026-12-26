#!/usr/bin/env python3
"""
Tally .900 Data Extractor
Extracts unique Customer / Vendor names, phone numbers, and purchased items
from Tally's binary .900 files inside Data.zip and exports them to Excel (.xlsx).
"""

import os
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

# Regexes for UTF-16LE strings and Tally patterns
UTF16_STR_RE = re.compile(rb"(?:[\x20-\x7e]\x00){3,}")
PHONE_RE = re.compile(r"(?:\+?91[\s-]?)?[6-9]\d{9}|\b0\d{2,4}[\s-]?\d{6,8}\b")
VOUCHER_GUID_RE = re.compile(r"^[0-9a-f]{8,9}-[0-9a-f]{8}-[0-9a-f]{8}$", re.IGNORECASE)
DATE_RE = re.compile(r"^\(?(\d{1,2}-[A-Za-z]{3}-\d{4})")
GSTIN_RE = re.compile(r"^\s*\d{2}[A-Z]{5}\d{4}[A-Z]\d[Z][A-Z0-9]\s*$")

# Common non-item strings to filter out from voucher items
NON_ITEM_STRINGS = {
    "india", "maharashtra", "gujarat", "delhi", "karnataka", "tamil nadu",
    "rajasthan", "uttar pradesh", "west bengal", "madhya pradesh", "telangana",
    "andhra pradesh", "kerala", "punjab", "haryana", "bihar", "odisha",
    "default", "regular", "composition", "unregistered", "consumer",
    "sales", "purchase", "cgst", "sgst", "igst", "round off", "rounding off",
    "input cgst", "input sgst", "input igst", "output cgst", "output sgst",
    "output igst", "cash", "bank", "hdfc", "icici", "sbi", "axis",
    "sundry debtors", "sundry creditors", "primary", "not applicable",
}


def extract_utf16_strings(data: bytes) -> list[tuple[int, str]]:
    """Extract (offset, decoded_string) pairs from UTF-16LE binary data."""
    results = []
    for m in UTF16_STR_RE.finditer(data):
        s = m.group().decode("utf-16le", errors="ignore").strip()
        if s:
            results.append((m.start(), s))
    return results


def clean_phone_numbers(text: str) -> list[str]:
    """Extract and normalize phone numbers from a string."""
    # Remove spaces/dashes inside potential numbers for matching
    compact = re.sub(r"[\s-]+", "", text)
    matches = re.findall(r"(?:\+?91)?([6-9]\d{9})", compact)
    seen = []
    for m in matches:
        if m not in seen:
            seen.append(m)
    return seen


def parse_ledgers_with_phones(mgr_bytes: bytes, company_guid: str) -> dict[str, dict]:
    """
    Parse Manager.900 to extract unique customer/vendor names and their phone numbers.
    """
    guid_bytes = company_guid.encode("utf-16le")
    parties: dict[str, dict] = {}

    pos = 0
    while True:
        idx = mgr_bytes.find(guid_bytes, pos)
        if idx == -1:
            break
        pos = idx + len(guid_bytes)

        # Look in a window around the company GUID for party name & phone
        win_start = max(0, idx - 350)
        win_end = min(len(mgr_bytes), idx + 350)
        chunk = mgr_bytes[win_start:win_end]
        strings = [s for _, s in extract_utf16_strings(chunk)]

        phones = []
        gstin = ""
        state = ""
        candidate_names = []

        for s in strings:
            if company_guid in s:
                continue
            # Check phones
            found_phones = clean_phone_numbers(s)
            if found_phones:
                for p in found_phones:
                    if p not in phones:
                        phones.append(p)
                continue
            # Check GSTIN
            if GSTIN_RE.match(s):
                gstin = s.strip()
                continue
            # Skip known metadata
            low = s.lower().strip()
            if low in {"india", "default", "regular", "unregistered", "consumer", "acpl"}:
                continue
            if low in {"maharashtra", "gujarat", "delhi", "karnataka", "tamil nadu", "rajasthan"}:
                state = s.strip()
                continue
            if re.fullmatch(r"\d{6}", s.strip()):  # pincode
                continue
            if "@" in s:  # email
                continue
            candidate_names.append(s.strip())

        if not phones:
            continue

        # In Tally Manager.900, the party/ledger name typically appears as the
        # first or last clean name in the record, often repeated.
        name = ""
        # Prefer a name that appears more than once in the window, or the last non-address string
        counts = defaultdict(int)
        for c in candidate_names:
            # Strip leading Tally length/tag char if it's a symbol like $, &, ., "
            cleaned = re.sub(r'^[^A-Za-z0-9]+', '', c).strip()
            if len(cleaned) >= 3:
                counts[cleaned] += 1

        if counts:
            # Pick the most frequent, or if tie, the last one (Tally puts ledger name at end too)
            name = max(counts.keys(), key=lambda k: (counts[k], len(k)))

        if not name or len(name) < 3:
            continue

        key = name.upper()
        if key not in parties:
            parties[key] = {
                "name": name,
                "phones": [],
                "gstin": gstin,
                "state": state,
                "items": [],
            }
        for p in phones:
            if p not in parties[key]["phones"]:
                parties[key]["phones"].append(p)
        if gstin and not parties[key]["gstin"]:
            parties[key]["gstin"] = gstin
        if state and not parties[key]["state"]:
            parties[key]["state"] = state

    return parties


def parse_transactions(tran_bytes: bytes, parties: dict[str, dict]) -> None:
    """
    Parse TranMgr.900 to find what each customer/vendor bought or sold with us.
    """
    # Build fast lookup of party names in UTF-16LE
    for key, info in parties.items():
        name = info["name"]
        needle = name.encode("utf-16le")
        items_found = set()
        pos = 0
        occurrences = 0
        while occurrences < 50:  # cap per party for speed
            idx = tran_bytes.find(needle, pos)
            if idx == -1:
                break
            pos = idx + len(needle)
            occurrences += 1

            # Look ahead in the voucher record (up to 3000 bytes) for item/ledger names
            chunk = tran_bytes[idx:min(len(tran_bytes), idx + 3000)]
            strings = [s for _, s in extract_utf16_strings(chunk)]

            for s in strings:
                cleaned = re.sub(r'^[^A-Za-z0-9]+', '', s).strip()
                if not cleaned or len(cleaned) < 3:
                    continue
                low = cleaned.lower()
                if low == key.lower():
                    continue
                if low in NON_ITEM_STRINGS:
                    continue
                if VOUCHER_GUID_RE.match(cleaned) or DATE_RE.match(s) or GSTIN_RE.match(s):
                    continue
                if "42b659e1" in low:
                    continue
                if re.fullmatch(r"[\d\s,./-]+", cleaned):
                    continue
                # Skip address-like lines
                if any(w in low for w in ("road", "nagar", "floor", "mumbai", "vasai", "estate", "marg", "gali", "shop no", "plot no", "bldg", "building")):
                    continue
                items_found.add(cleaned)

        info["items"] = sorted(items_found)[:30]  # keep up to 30 unique items


def write_xlsx(rows: list[list[str]], output_path: Path) -> None:
    """Write rows to a clean .xlsx file using only Python standard library."""
    # Build shared strings
    shared_strings = []
    ss_index = {}

    def get_ss_idx(val: str) -> int:
        if val not in ss_index:
            ss_index[val] = len(shared_strings)
            shared_strings.append(val)
        return ss_index[val]

    # Pre-populate shared strings
    for row in rows:
        for cell in row:
            get_ss_idx(str(cell))

    # 1. [Content_Types].xml
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/sharedStrings.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )

    # 2. _rels/.rels
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    # 3. xl/_rels/workbook.xml.rels
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/sharedStrings" Target="sharedStrings.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    # 4. xl/workbook.xml
    workbook = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Customers &amp; Vendors" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    # 5. xl/styles.xml (bold header style at index 1)
    styles = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="2">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )

    # 6. xl/sharedStrings.xml
    ss_items = "".join(f"<si><t>{escape(s)}</t></si>" for s in shared_strings)
    shared_strings_xml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        f'count="{len(shared_strings)}" uniqueCount="{len(shared_strings)}">'
        f'{ss_items}</sst>'
    )

    # 7. xl/worksheets/sheet1.xml
    col_letters = ["A", "B", "C", "D", "E", "F"]
    sheet_rows = []
    for r_idx, row in enumerate(rows, start=1):
        style_attr = ' s="1"' if r_idx == 1 else ""
        cells = []
        for c_idx, val in enumerate(row):
            ref = f"{col_letters[c_idx]}{r_idx}"
            idx = get_ss_idx(str(val))
            cells.append(f'<c r="{ref}" t="s"{style_attr}><v>{idx}</v></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<cols>'
        '<col min="1" max="1" width="35" customWidth="1"/>'
        '<col min="2" max="2" width="24" customWidth="1"/>'
        '<col min="3" max="3" width="20" customWidth="1"/>'
        '<col min="4" max="4" width="16" customWidth="1"/>'
        '<col min="5" max="5" width="60" customWidth="1"/>'
        '</cols>'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        '</worksheet>'
    )

    with zipfile.ZipFile(output_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/workbook.xml", workbook)
        zf.writestr("xl/styles.xml", styles)
        zf.writestr("xl/sharedStrings.xml", shared_strings_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def main() -> None:
    zip_path = Path("Data.zip")
    output_path = Path("customers_vendors.xlsx")
    company_guid = "42b659e1-fcb4-450b-9133-40b651a0c193"

    print(f"Reading {zip_path}...")
    with zipfile.ZipFile(zip_path) as z:
        mgr_bytes = z.read("Data/10009/Manager.900")
        tran_bytes = z.read("Data/10009/TranMgr.900")

    print("Extracting unique customer/vendor names and phone numbers...")
    parties = parse_ledgers_with_phones(mgr_bytes, company_guid)
    print(f"Found {len(parties)} unique parties with phone numbers.")

    print("Matching transactions to see what they bought/sold...")
    parse_transactions(tran_bytes, parties)

    rows = [["Customer / Vendor Name", "Phone Number(s)", "GSTIN", "State", "Items / Products Bought"]]
    for key in sorted(parties.keys()):
        p = parties[key]
        rows.append([
            p["name"],
            ", ".join(p["phones"]),
            p["gstin"],
            p["state"],
            ", ".join(p["items"]) if p["items"] else "",
        ])

    write_xlsx(rows, output_path)
    print(f"Saved {len(rows) - 1} records to {output_path.resolve()}")


if __name__ == "__main__":
    main()
