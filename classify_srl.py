#!/usr/bin/env python3
"""Classify Romanian SRL companies into industries using only the company name.

Usage: python classify_srl.py firme.csv [-o output.csv]

Input : '^'-delimited file with DENUMIRE and FORMA_JURIDICA columns.
Output: one row per SRL with industry, confidence, matched keyword, other matches.
"""
import argparse
import csv
import re
import sys
import unicodedata
from collections import Counter

# Regexes run on the upper-case, diacritic-free name. Order matters: when a name
# matches several industries, the first one listed wins.
RULES = [
    ("Healthcare & Pharma",
     r"\bMED\b|MEDICAL|MEDICAMENT|MEDINTERN|SMILEMED|\bDENTAR|\w*DENT\b|SMILYDENT|PHARM|\bFARM MED\b|ORTO\b|GYN"),
    ("Security & Investigations", r"SECURITY|SECURITATE|DETECTIV"),
    ("Insurance & Finance", r"ASIGURAR|FINEXPERT|FINANC|CREDIT|CAPITAL|SOLEXFIN"),
    ("Accounting, Audit & Tax", r"AUDIT|\bTAX\b|ALLTAX|CONTA|EUROCONT"),
    ("Education & Childcare", r"EDUCATIE|SCOALA|GRADINIT|\bKIDS\b"),
    ("Beauty & Personal Care", r"BEAUTY|COSMETIC|PARFUM|COAFOR|\bSALON\b"),
    ("Sports, Events & Entertainment", r"(?<!TAXI-)\bCLUB\b|CELEBRATION|EVENT|FOTBAL"),
    ("Tourism & Hospitality", r"\bTOUR\b|TOURISM|TRAVEL|PENSIUNE|HOTEL|INCOMING|VERTOUR"),
    ("Food Service (restaurants, bars)",
     r"RESTAUR|FAST-FOOD|PIZZA|\bBAR\b|ALIMENTATIE PUBLICA|CATERING"),
    ("Media, Advertising & Publishing", r"MEDIA|EDITUR|\bFILM\b|PHOTO|FOTO\b|\bADV?ERT"),
    ("Real Estate", r"IMOB|IMMOB"),
    ("Construction & Installations",
     r"CONSTR|\w*CONS(TRUCT)?\b(?!.*CONSULT)|CONSVEL|INSTAL|\bBUILD|INVELITORI|HIDROIZOL|ROAD\b|AUTOROAD"),
    ("Automotive (sales, parts, repair)",
     r"\bAUTO\b(?!.*TRANS)|REPAUTO|\bCARS?\b|MOTORS|TUNING|TIRES|\bAUTO PARTS"),
    ("Transport & Logistics",
     r"\w*TRANS\b|^TRANS\b|TRANSPORT|TRANSCOM|SPEDITION|EXPEDITII|LOGISTIC|CARGO|CURIER|\bTAXI"),
    ("IT & Software",
     r"SOFT|COMPUTER|\bIT\b|WEB|CIBERNET|\bNET\b|\bDATA\b|SYSTEMS? PRO|\bTECH\b|SPEEDNET"),
    ("Electronics & Electrical",
     r"ELECTR|ELECTRONIC"),
    ("Energy, Fuels & Petroleum", r"ENERGY|ENERG|SOLAR\b|PETROL|\bOIL\b|\bPECO\b"),
    ("Forestry, Wood & Furniture",
     r"FOREST|\bLEMN|HOLZ|MOBIL(A|\b)|\bMOB\b|PRODMOB"),
    ("Agriculture, Livestock & Fishing",
     r"\bAGR[AOI]|INTERAGRO|COMAGRI|\bFARM\b|\w+FARM\b|\bFERM|\bFISH|APIS\b|STUPAR|\bOVIN|OVINEX|PLANT|GARDEN"),
    ("Food & Beverage (production, retail)",
     r"FOOD|FRUCT|FRESH|SWEET|CARNE|LACTO|DRINKS|MOARA|\bVIN"),
    ("Textiles, Clothing, Footwear & Jewellery",
     r"FASHION|TEXTIL|CLOTHES|COUTURE|TRICO|SHOES|\bMODA\b|MODEL.*SHOP|BIJUTER"),
    ("Flowers & Decor", r"FLOWER|BLUMEN|FLORIS|\bDECOR"),
    ("Manufacturing & Materials (metal, glass, plastics)",
     r"METAL|ALUMIN|INOX|GLASS|STICLARIE|PLAST|MARMUR|RULMENT|UTILAJ|FRIGO|FELT\b|MATERIALS"),
    ("Design, Art & Architecture", r"DESIGN|\bART\b|PEISAG|STUDIO|GRAFIC|URBI"),
    ("Environment & Cleaning", r"SALUBR|RECICL|CLEAN|\bECO\b"),
    ("Consulting & Business Services",
     r"CONSULT|MANAGEMENT|MARKETING|SONDAJE|LEADERSHIP|\bHR\b|\bBIROU"),
    ("Engineering & Technical", r"ENGINEERING|TEHNIC|TECHNIC|TECHNOLOG|TEHNO"),
    ("Holding & Investments", r"INVEST|HOLDING|DEVELOPMENT"),
]

# Weak signals: they say "this firm trades or provides services", not in what.
GENERIC = [
    ("Trade / Import-Export (unspecified)",
     r"IMPEX|IMPORT|EXPORT|EXIM|IMEX|COMERT|COMERCIAL|COMMERCIAL|TRADING|\bTRADE\b|DISTRIBU|"
     r"\bSTORE\b|\bSHOP\b|SHOPPING|MARKET\b|\bCOM\b|\w*COM\b|\w*COMEX\b|\bPROD\w*"),
    ("General Services (unspecified)", r"SERV|PRESTAR|PREST\b"),
]

UNCLASSIFIED = "Unclassified (name gives no clue)"

LEGAL_SUFFIX = re.compile(r"\bS\.?\s?R\.?\s?L\b\.?(\s*-\s*D\b\.?)?")


def normalize(name):
    text = unicodedata.normalize("NFKD", name.upper())
    text = "".join(c for c in text if not unicodedata.combining(c))
    # Words that contain a keyword by accident.
    text = re.sub(r"\b(INDEPENDENT|STUDENT)\b", " ", text)
    return " ".join(LEGAL_SUFFIX.sub(" ", text).split())


def find(rules, text):
    hits = []
    for industry, pattern in rules:
        match = re.search(pattern, text)
        if match:
            hits.append((industry, match.group(0).strip()))
    return hits


def classify(name):
    """Return (industry, confidence, matched keyword, other industries)."""
    text = normalize(name)
    hits = find(RULES, text)
    if hits:
        confidence = "medium" if len(hits) > 1 else "high"
        return hits[0][0], confidence, hits[0][1], "; ".join(h[0] for h in hits[1:])
    hits = find(GENERIC, text)
    if hits:
        return hits[0][0], "low", hits[0][1], "; ".join(h[0] for h in hits[1:])
    return UNCLASSIFIED, "none", "", ""


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input")
    parser.add_argument("-o", "--output", default="srl_classified.csv")
    args = parser.parse_args()

    with open(args.input, encoding="utf-8-sig", newline="") as f:
        # QUOTE_NONE: names contain stray double quotes.
        reader = csv.DictReader(f, delimiter="^", quoting=csv.QUOTE_NONE)
        missing = {"DENUMIRE", "FORMA_JURIDICA"} - set(reader.fieldnames or [])
        if missing:
            sys.exit(f"Missing columns: {', '.join(sorted(missing))}")
        rows = [r for r in reader if (r["FORMA_JURIDICA"] or "").strip() == "SRL"]

    counts = Counter()
    with open(args.output, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["DENUMIRE", "CUI", "JUDET", "INDUSTRY", "CONFIDENCE",
                         "MATCHED_KEYWORD", "OTHER_MATCHES"])
        for r in rows:
            industry, confidence, keyword, others = classify(r["DENUMIRE"])
            counts[industry] += 1
            writer.writerow([r["DENUMIRE"], r.get("CUI", ""), r.get("ADR_JUDET", ""),
                             industry, confidence, keyword, others])

    print(f"SRL companies: {len(rows)} -> {args.output}\n")
    for industry, n in counts.most_common():
        print(f"{n:5d}  {n / max(len(rows), 1):6.1%}  {industry}")


if __name__ == "__main__":
    main()
