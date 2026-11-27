#!/usr/bin/env python3
"""Dotaz na TED (nadlimitní zakázky v EU) přes veřejné API v3, bez klíče.

Vrací na stdout JSON se stejnými názvy polí, jaké má tabulka `zakazky`
v zakazky.db, aby se oba zdroje daly slučovat bez přemapování.

Příklady:
  bin/ted.py --cpv '45*' --cpv '71*' --nuts CZ020 CZ010
  bin/ted.py --text elektroinstalace --dny 30
  bin/ted.py --cpv '45310000' --vse        # i zakázky s prošlou lhůtou
"""
import argparse
import json
import sys
import urllib.error
import urllib.request

API = "https://api.ted.europa.eu/v3/notices/search"
UA = "digihood-hlidac-zakazek/0.1 (+digihoodcz@gmail.com)"

FIELDS = [
    "publication-number", "notice-title", "organisation-name-buyer",
    "deadline-receipt-tender-date-lot", "classification-cpv",
    "estimated-value-lot", "estimated-value-cur-lot",
    "contract-nature-main-proc", "notice-type", "procedure-type", "BT-5071-Lot",
    # kontakt na zadavatele
    "organisation-person-buyer", "organisation-email-buyer", "organisation-tel-buyer",
    "organisation-internet-address-buyer", "organisation-street-buyer",
    "organisation-city-buyer",
    # termín realizace
    "contract-duration-start-date-lot", "contract-duration-end-date-lot",
    "duration-period-value-lot", "duration-period-unit-lot",
]

DRUH = {"works": "Stavební práce", "services": "Služby", "supplies": "Dodávky"}
JEDNOTKY = {"DAY": "dní", "WEEK": "týdnů", "MONTH": "měsíců", "YEAR": "let"}


def jazyk(val, preferuj=("ces", "eng")):
    """notice-title a organisation-name-buyer jsou slovníky podle jazyka."""
    if isinstance(val, dict):
        for kod in preferuj:
            if val.get(kod):
                val = val[kod]
                break
        else:
            val = next(iter(val.values()), None)
    if isinstance(val, list):
        val = val[0] if val else None
    return val


def dotaz(query, limit):
    """Stáhne všechny stránky výsledku (TED stránkuje po 250 záznamech)."""
    notices, token, celkem = [], None, None
    while True:
        telo = {"query": query, "limit": min(250, limit - len(notices)),
                "fields": FIELDS, "paginationMode": "ITERATION"}
        if token:
            telo["iterationNextToken"] = token
        req = urllib.request.Request(
            API, data=json.dumps(telo).encode(),
            headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            sys.exit(f"TED API {e.code}: {e.read().decode('utf-8', 'replace')[:300]}")
        celkem = data.get("totalNoticeCount", 0)
        notices += data.get("notices") or []
        token = data.get("iterationNextToken")
        if not token or len(notices) >= min(limit, celkem):
            return notices, celkem


def radek(n):
    pub = n.get("publication-number")
    cpv = n.get("classification-cpv") or []
    lhuty = sorted(d[:10] for d in n.get("deadline-receipt-tender-date-lot") or [])
    hodnota = (n.get("estimated-value-lot") or [None])[0]
    mena = (n.get("estimated-value-cur-lot") or [None])[0]
    od = sorted(d[:10] for d in n.get("contract-duration-start-date-lot") or [])
    do = sorted(d[:10] for d in n.get("contract-duration-end-date-lot") or [])
    delka = (n.get("duration-period-value-lot") or [None])[0]
    jednotka = (n.get("duration-period-unit-lot") or [None])[0]
    ulice = jazyk(n.get("organisation-street-buyer"))
    mesto = jazyk(n.get("organisation-city-buyer"))
    return {
        "id_nipez": None,
        "id_ted": pub,
        "evid_cislo_vvz": None,
        "nazev": jazyk(n.get("notice-title")),
        "nazev_casti": None,
        "popis": None,
        "druh": DRUH.get(n.get("contract-nature-main-proc"), n.get("contract-nature-main-proc")),
        "rezim": "Nadlimitní",
        "druh_postupu": n.get("procedure-type"),
        "stav": n.get("notice-type"),
        "cpv": cpv[0] if cpv else None,
        "cpv_vedlejsi": " ".join(sorted(set(cpv[1:]) - {cpv[0]})) or None,
        "nuts": " ".join(sorted(set(n.get("BT-5071-Lot") or []))) or None,
        "hodnota_czk": float(hodnota) if hodnota and mena == "CZK" else None,
        "hodnota_mena": mena,
        "lhuta_nabidky": lhuty[0] if lhuty else None,
        "pocet_nabidek": None,
        "zadavatel": jazyk(n.get("organisation-name-buyer")),
        "ico": None,
        "kontakt_osoba": jazyk(n.get("organisation-person-buyer")),
        "kontakt_email": jazyk(n.get("organisation-email-buyer")),
        "kontakt_telefon": jazyk(n.get("organisation-tel-buyer")),
        "kontakt_web": jazyk(n.get("organisation-internet-address-buyer")),
        "adresa_zadavatele": ", ".join(x for x in (ulice, mesto) if x) or None,
        "plneni_od": od[0] if od else None,
        "plneni_do": do[-1] if do else None,
        "doba_trvani": (f"{delka} {JEDNOTKY.get(jednotka, jednotka)}"
                        if delka and jednotka else None),
        "odkaz": f"https://ted.europa.eu/cs/notice/{pub}/html",
        "zdroj_dat": "TED",
    }


def main():
    a = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--cpv", action="append", default=[],
                   help="CPV kód, lze i s hvězdičkou ('45*'). Opakovatelné.")
    a.add_argument("--text", action="append", default=[],
                   help="Fulltext v oznámení. Opakovatelné (spojeno OR).")
    a.add_argument("--nuts", nargs="+", default=[],
                   help="Filtr na místo plnění, prefix NUTS (CZ020). Filtruje se po stažení.")
    a.add_argument("--dny", type=int, help="Jen oznámení zveřejněná za posledních N dní.")
    a.add_argument("--vse", action="store_true",
                   help="Nefiltrovat na budoucí lhůtu (jinak jen zakázky, kde lze ještě podat).")
    a.add_argument("--limit", type=int, default=500, help="Maximum záznamů (výchozí 500).")
    args = a.parse_args()

    casti = ["buyer-country=CZE"]
    if not args.vse:
        casti.append("deadline-receipt-tender-date-lot>=today()")
    if args.dny:
        casti.append(f"publication-date>=today(-{args.dny})")
    if args.cpv:
        casti.append("classification-cpv IN ({})".format(", ".join(args.cpv)))
    if args.text:
        slova = " OR ".join(f'"{t}"' for t in args.text)
        casti.append(f"FT ~ ({slova})")
    query = " AND ".join(casti)

    notices, celkem = dotaz(query, args.limit)
    radky = [radek(n) for n in notices]
    if args.nuts:
        pref = tuple(args.nuts)
        radky = [r for r in radky if (r["nuts"] or "").strip() and
                 any(k.startswith(pref) for k in r["nuts"].split())]

    json.dump({"dotaz": query, "celkem_v_TED": celkem, "stazeno": len(notices),
               "po_filtru_nuts": len(radky), "zakazky": radky},
              sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == "__main__":
    main()
