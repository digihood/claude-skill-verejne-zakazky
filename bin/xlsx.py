#!/usr/bin/env python3
"""Zapíše seznam zakázek do .xlsx. Jen standardní knihovna, žádné závislosti.

Formát .xlsx je ZIP s XML, takže se dá napsat přímo; openpyxl v systému není
a chybí i pip, takže tahle cesta nepotřebuje nic doinstalovat.

Na vstup jde JSON ze stdin nebo ze souboru - buď seznam řádků, nebo objekt
s klíčem "zakazky" (přesně to, co vrací bin/ted.py a bin/profil.py).

Datum a čas se zapisují jako text v ISO formátu. Řadí se správně a ušetří to
převod na excelové sériové číslo.

Příklady:
  bin/ted.py --cpv '45*' | bin/xlsx.py -o zakazky.xlsx
  bin/xlsx.py vysledky.json -o zakazky.xlsx --list "Stavební práce"
"""
import argparse
import json
import sys
import zipfile
from datetime import datetime, timezone
from xml.sax.saxutils import escape, quoteattr

# Pořadí sloupců. Co v datech není, se vynechá; neznámé klíče se přidají na konec.
PORADI = [
    "skore", "proc", "nazev", "nazev_casti", "zadavatel", "ico", "rezim", "druh",
    "druh_postupu", "stav", "cpv", "cpv_vedlejsi", "nuts", "hodnota_czk", "hodnota_mena",
    "lhuta_nabidky", "plneni_od", "plneni_do", "doba_trvani",
    "kontakt_osoba", "kontakt_email", "kontakt_telefon", "kontakt_web",
    "adresa_zadavatele", "datum_uverejneni", "pocet_nabidek", "vitez", "vitezna_cena",
    "zdroj_dat", "varovani", "slouceno", "id_nipez", "id_ted", "evid_cislo_vvz",
    "id_nastroj", "snapshot", "popis", "dokumenty",
    "odkaz", "odkaz_na_profil", "adresa_profilu",
]
HLAVICKY = {
    "skore": "Skóre", "proc": "Proč se hodí", "nazev": "Název zakázky",
    "nazev_casti": "Název části", "zadavatel": "Zadavatel", "ico": "IČO",
    "rezim": "Režim", "druh": "Druh", "druh_postupu": "Druh postupu", "stav": "Stav",
    "cpv": "CPV", "cpv_vedlejsi": "Vedlejší CPV", "nuts": "NUTS",
    "hodnota_czk": "Předpokl. hodnota (CZK)", "hodnota_mena": "Měna",
    "lhuta_nabidky": "Lhůta pro podání", "datum_uverejneni": "Uveřejněno",
    "plneni_od": "Plnění od", "plneni_do": "Plnění do", "doba_trvani": "Doba trvání",
    "kontakt_osoba": "Kontaktní osoba", "kontakt_email": "E-mail",
    "kontakt_telefon": "Telefon", "kontakt_web": "Web zadavatele",
    "adresa_zadavatele": "Sídlo zadavatele",
    "pocet_nabidek": "Počet nabídek", "vitez": "Vítěz", "vitezna_cena": "Vítězná cena",
    "zdroj_dat": "Zdroj", "id_nipez": "ID NIPEZ", "id_ted": "TED č.",
    "evid_cislo_vvz": "Evid. číslo VVZ", "id_nastroj": "ID v nástroji",
    "snapshot": "Snapshot", "popis": "Předmět", "dokumenty": "Dokumentů",
    "odkaz": "Odkaz", "odkaz_na_profil": "Profil zadavatele", "adresa_profilu": "Adresa profilu",
}
SIRKY = {
    "skore": 7, "proc": 52, "nazev": 52, "nazev_casti": 30, "zadavatel": 34, "ico": 11,
    "rezim": 17, "druh": 15, "druh_postupu": 24, "stav": 16, "cpv": 11, "cpv_vedlejsi": 14,
    "nuts": 12, "hodnota_czk": 16, "hodnota_mena": 7, "lhuta_nabidky": 20,
    "datum_uverejneni": 20, "pocet_nabidek": 8, "vitez": 30, "vitezna_cena": 14,
    "zdroj_dat": 10, "popis": 60, "dokumenty": 11, "varovani": 46, "slouceno": 9,
    "plneni_od": 12, "plneni_do": 12, "doba_trvani": 13, "kontakt_osoba": 22,
    "kontakt_email": 30, "kontakt_telefon": 16, "kontakt_web": 30, "adresa_zadavatele": 40,
}
ODKAZOVE = {"odkaz", "odkaz_na_profil", "adresa_profilu", "kontakt_web"}
# Rozpad skóre do tabulky nepatří, slouží k formulaci sloupce `proc`.
VYNECHAT = {"slozky"}
CISELNE = {"skore", "hodnota_czk", "pocet_nabidek", "vitezna_cena"}

STYLES = """<?xml version="1.0" encoding="UTF-8"?>
<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0"/></numFmts>
<fonts count="3">
 <font><sz val="11"/><name val="Calibri"/></font>
 <font><b/><sz val="11"/><name val="Calibri"/></font>
 <font><u/><color rgb="FF0563C1"/><sz val="11"/><name val="Calibri"/></font>
</fonts>
<fills count="3">
 <fill><patternFill patternType="none"/></fill>
 <fill><patternFill patternType="gray125"/></fill>
 <fill><patternFill patternType="solid"><fgColor rgb="FFEDEDED"/><bgColor indexed="64"/></patternFill></fill>
</fills>
<borders count="1"><border/></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="4">
 <xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>
 <xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>
 <xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>
 <xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>
</cellXfs>
</styleSheet>"""

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
</Relationships>"""

WB_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""


def sloupec(i):
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    i += 1
    while i:
        i, zbytek = divmod(i - 1, 26)
        s = chr(65 + zbytek) + s
    return s


def skalar(v):
    """Složené hodnoty zploští na krátký text; u seznamu objektů stačí počet."""
    if isinstance(v, list):
        if v and isinstance(v[0], dict):
            return len(v)
        return "; ".join(str(x) for x in v) or None
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return v


def bunka(ref, hodnota, klic, odkaz_rid=None):
    if hodnota is None or hodnota == "":
        return ""
    if klic in CISELNE:
        try:
            return f'<c r="{ref}" s="3"><v>{float(hodnota)}</v></c>'
        except (TypeError, ValueError):
            pass
    styl = ' s="2"' if odkaz_rid else ""
    return (f'<c r="{ref}"{styl} t="inlineStr"><is><t xml:space="preserve">'
            f'{escape(str(hodnota))}</t></is></c>')


def sheet(radky, klice):
    sirka = "".join(
        f'<col min="{i+1}" max="{i+1}" width="{SIRKY.get(k, 18)}" customWidth="1"/>'
        for i, k in enumerate(klice))

    out = [f'<row r="1">' + "".join(
        f'<c r="{sloupec(i)}1" s="1" t="inlineStr"><is><t>'
        f'{escape(HLAVICKY.get(k, k))}</t></is></c>' for i, k in enumerate(klice)) + "</row>"]

    odkazy, rels, rid = [], [], 2
    for n, r in enumerate(radky, start=2):
        bunky = []
        for i, k in enumerate(klice):
            ref = f"{sloupec(i)}{n}"
            v = skalar(r.get(k))
            if k in ODKAZOVE and v:
                rid += 1
                rels.append(f'<Relationship Id="rId{rid}" '
                            f'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                            f'relationships/hyperlink" Target={quoteattr(str(v))} '
                            f'TargetMode="External"/>')
                odkazy.append(f'<hyperlink ref="{ref}" r:id="rId{rid}"/>')
                bunky.append(bunka(ref, v, k, odkaz_rid=rid))
            else:
                bunky.append(bunka(ref, v, k))
        out.append(f'<row r="{n}">' + "".join(bunky) + "</row>")

    posledni = f"{sloupec(len(klice) - 1)}{len(radky) + 1}"
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheetViews><sheetView workbookViewId="0">
<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>
</sheetView></sheetViews>
<cols>{sirka}</cols>
<sheetData>{''.join(out)}</sheetData>
<autoFilter ref="A1:{posledni}"/>
{'<hyperlinks>' + ''.join(odkazy) + '</hyperlinks>' if odkazy else ''}
</worksheet>"""

    sheet_rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships '
                  'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                  + "".join(rels) + "</Relationships>") if rels else None
    return xml, sheet_rels


def zapis(cesta, radky, nazev_listu):
    klice = [k for k in PORADI
             if k not in VYNECHAT and any(r.get(k) not in (None, "", []) for r in radky)]
    # dict.fromkeys drží pořadí a odfiltruje opakování; `k not in klice` by uvnitř
    # komprehenze testovalo seznam před přiřazením a klíče by přibývaly za každý řádek.
    klice += list(dict.fromkeys(
        k for r in radky for k in r
        if k not in klice and k not in PORADI and k not in VYNECHAT))
    sheet_xml, sheet_rels = sheet(radky, klice)

    wb = f"""<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
 xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name={quoteattr(nazev_listu[:31])} sheetId="1" r:id="rId1"/></sheets>
</workbook>"""

    core = f"""<?xml version="1.0" encoding="UTF-8"?>
<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"
 xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/"
 xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<dc:title>Veřejné zakázky</dc:title>
<dcterms:created xsi:type="dcterms:W3CDTF">{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}</dcterms:created>
</cp:coreProperties>"""

    with zipfile.ZipFile(cesta, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", CONTENT_TYPES)
        z.writestr("_rels/.rels", ROOT_RELS)
        z.writestr("docProps/core.xml", core)
        z.writestr("xl/workbook.xml", wb)
        z.writestr("xl/_rels/workbook.xml.rels", WB_RELS)
        z.writestr("xl/styles.xml", STYLES)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)
        if sheet_rels:
            z.writestr("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels)
    return klice


def main():
    a = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("vstup", nargs="?", help="JSON soubor; bez něj se čte stdin.")
    a.add_argument("-o", "--out", default="zakazky.xlsx", help="Výstupní .xlsx.")
    a.add_argument("--list", default="Zakázky", help="Název listu.")
    args = a.parse_args()

    data = json.load(open(args.vstup, encoding="utf-8") if args.vstup else sys.stdin)
    radky = data if isinstance(data, list) else data.get("zakazky") or []
    if not radky:
        sys.exit("Na vstupu nejsou žádné zakázky.")

    klice = zapis(args.out, radky, args.list)
    print(f"{args.out}: {len(radky)} řádků, {len(klice)} sloupců ({', '.join(klice)})")


if __name__ == "__main__":
    main()
