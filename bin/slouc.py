#!/usr/bin/env python3
"""Sloučí výstupy z bin/ted.py a bin/profil.py, odstraní duplikáty a oboduje výsledek.

Skóre je dané tabulkou, ne úsudkem, aby dva stejné dotazy daly stejné pořadí.
Rozpad bodů zůstává v poli `slozky`, aby šlo napsat, proč se zakázka zobrazuje.

Příklad:
  bin/slouc.py --vstup /tmp/ted.json --vstup /tmp/profily.json \\
      --cpv 45310000 45311000 --hodnota-max 3000000 > /tmp/vysledek.json
"""
import argparse
import json
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "zakazky.db"

VYRADIT_POSTUP = ("přímé zadání", "bez uveřejnění")
VYRADIT_STAV = ("zrušen", "dokončen", "ukončeno plnění", "neúspěšný")


def normalizuj(s):
    """Název na malá písmena bez diakritiky a interpunkce - pro párování duplikátů."""
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def den(s):
    """Z '2026-12-30T09:00:00' nebo '2026-12-30' udělá date, jinak None."""
    try:
        return datetime.fromisoformat((s or "")[:19]).date()
    except ValueError:
        return None


def pouzitelna(r, dnes):
    lhuta = den(r.get("lhuta_nabidky"))
    if lhuta and lhuta < dnes:
        return False
    stav = (r.get("stav") or "").lower()
    if any(v in stav for v in VYRADIT_STAV):
        return False
    postup = (r.get("druh_postupu") or "").lower()
    return not any(v in postup for v in VYRADIT_POSTUP)


def klice(r):
    """Klíče pro deduplikaci, v pořadí spolehlivosti."""
    for pole in ("id_nipez", "evid_cislo_vvz", "id_ted"):
        if r.get(pole):
            yield f"{pole}:{r[pole]}"
    # TED neuvádí IČO zadavatele, tak se zadavatel páruje podle názvu. Bez toho
    # projdou dvě oznámení téže znovu vyhlášené zakázky jako dvě různé zakázky.
    zadavatel = r.get("ico") or normalizuj(r.get("zadavatel"))
    if zadavatel and r.get("nazev"):
        yield f"nazev:{zadavatel}:{normalizuj(r['nazev'])}"


def dedup(radky):
    """Sloučí řádky podle klíčů; z opakovaně vyhlášené zakázky nechá tu s pozdější lhůtou."""
    videno, vysledek = {}, []
    for r in radky:
        shoda = next((videno[k] for k in klice(r) if k in videno), None)
        if shoda is None:
            vysledek.append(r)
            for k in klice(r):
                videno[k] = r
            continue
        # Stejná zakázka ze dvou zdrojů nebo znovu vyhlášená: vítězí pozdější lhůta,
        # při shodě ten řádek, který má vyplněno víc polí.
        nova, stara = den(r.get("lhuta_nabidky")), den(shoda.get("lhuta_nabidky"))
        lepsi = (nova and (not stara or nova > stara)) or (
            nova == stara and sum(v is not None for v in r.values())
            > sum(v is not None for v in shoda.values()))
        if lepsi:
            shoda.update({k: v for k, v in r.items() if v not in (None, "", [])})
        shoda["slouceno"] = shoda.get("slouceno", 1) + 1
        for k in klice(r):
            videno.setdefault(k, shoda)
    return vysledek


def body_shoda(cpv, cile):
    if not cpv or not cile:
        return 10, "jen klíčové slovo"
    if cpv in cile:
        return 40, f"CPV {cpv} přesně"
    if any(cpv[:4] == c[:4] for c in cile):
        return 30, f"CPV {cpv} ve stejné skupině {cpv[:4]}xxxx"
    if any(cpv[:2] == c[:2] for c in cile):
        return 15, f"CPV {cpv} ve stejné divizi {cpv[:2]}"
    return 10, f"CPV {cpv} mimo cílové kódy"


def body_lhuta(lhuta, dnes):
    if not lhuta:
        return 5, "lhůta neuvedena"
    dnu = (lhuta - dnes).days
    for mez, b in ((21, 20), (14, 15), (7, 10), (3, 5)):
        if dnu >= mez:
            return b, f"{dnu} dní na nabídku"
    return 0, f"jen {dnu} dní na nabídku"


def body_velikost(hodnota, vmin, vmax):
    if hodnota is None:
        return 8, "hodnota neuvedena"
    if (vmin is None or hodnota >= vmin) and (vmax is None or hodnota <= vmax):
        return 15, "hodnota v zadaném rozsahu"
    return 0, "hodnota mimo zadaný rozsah"


def body_postup(postup):
    p = (postup or "").lower()
    if "otevřen" in p or p == "open":
        return 15, "otevřené řízení"
    if "zjednodušené podlimitní" in p:
        return 12, "zjednodušené podlimitní řízení"
    if "uzavřená výzva" in p:
        return 5, "uzavřená výzva"
    return 0, f"postup {postup or 'neuveden'}"


def sidlo(con, ico):
    """Sídlo zadavatele ze snapshotu. Profilové XML ani TED u části řádků adresu nemá."""
    if not con or not ico:
        return None
    r = con.execute("select sidlo from zakazky where ico = ? and sidlo is not null limit 1",
                    (ico,)).fetchone()
    return r[0] if r else None


def konkurence(con, ico):
    """Průměrný počet nabídek u zadavatele ze snapshotu."""
    if not con or not ico:
        return None, None
    r = con.execute("select count(*), avg(pocet_nabidek) from zakazky "
                    "where ico = ? and pocet_nabidek > 0", (ico,)).fetchone()
    return (r[0], r[1]) if r and r[0] else (None, None)


def body_konkurence(zakazek, prumer):
    if not zakazek or prumer is None:
        return 5, "historie nabídek neznámá"
    if prumer <= 3:
        return 10, f"zadavatel dostává v průměru {prumer:.1f} nabídek ({zakazek} zakázek)"
    if prumer <= 6:
        return 6, f"zadavatel dostává v průměru {prumer:.1f} nabídek"
    return 3, f"vysoká konkurence, průměr {prumer:.1f} nabídek"


def obodovat(r, cile, vmin, vmax, con, dnes):
    lhuta = den(r.get("lhuta_nabidky"))
    zakazek, prumer = konkurence(con, r.get("ico"))
    slozky = dict(zip(
        ("shoda", "lhuta", "velikost", "postup", "konkurence"),
        (body_shoda(r.get("cpv"), cile), body_lhuta(lhuta, dnes),
         body_velikost(r.get("hodnota_czk"), vmin, vmax),
         body_postup(r.get("druh_postupu")), body_konkurence(zakazek, prumer))))

    varovani = []
    if lhuta and (lhuta - dnes).days < 5:
        varovani.append("lhůta pod 5 dní")
    if r.get("hodnota_czk") is None:
        varovani.append("chybí předpokládaná hodnota")
    if prumer is not None and prumer <= 1.2 and zakazek >= 5:
        varovani.append(f"zadavatel dostává téměř vždy jedinou nabídku ({zakazek} zakázek)")
    if not r.get("rezim"):
        varovani.append("nepodařilo se určit režim zakázky")
    if r.get("slouceno", 1) > 1:
        varovani.append(f"sloučeno z {r['slouceno']} oznámení, platí pozdější lhůta")
    if r.get("zdroj_dat") == "profil" and not r.get("nuts"):
        varovani.append("profilové XML neuvádí místo plnění")

    return {**r,
            "adresa_zadavatele": r.get("adresa_zadavatele") or sidlo(con, r.get("ico")),
            "skore": sum(b for b, _ in slozky.values()),
            "slozky": {k: {"body": b, "duvod": d} for k, (b, d) in slozky.items()},
            "varovani": varovani}


def main():
    a = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--vstup", action="append", required=True,
                   help="JSON z bin/ted.py nebo bin/profil.py. Opakovatelné.")
    a.add_argument("--cpv", nargs="*", default=[], help="Cílové CPV kódy pro bodování shody.")
    a.add_argument("--hodnota-min", type=float)
    a.add_argument("--hodnota-max", type=float)
    a.add_argument("--dny-min", type=int, default=0,
                   help="Vyřadit zakázky s kratší lhůtou než N dní.")
    a.add_argument("--limit", type=int, help="Nechat jen N nejlépe obodovaných.")
    args = a.parse_args()

    dnes = datetime.now().date()
    surove = []
    for cesta in args.vstup:
        d = json.load(open(cesta, encoding="utf-8"))
        surove += d if isinstance(d, list) else d.get("zakazky") or []

    pred = len(surove)
    radky = [r for r in surove if pouzitelna(r, dnes)]
    po_filtru = len(radky)
    radky = dedup(radky)
    con = sqlite3.connect(DB) if DB.exists() else None
    radky = [obodovat(r, args.cpv, args.hodnota_min, args.hodnota_max, con, dnes)
             for r in radky]

    if args.dny_min:
        mez = dnes + timedelta(days=args.dny_min)
        radky = [r for r in radky if not den(r.get("lhuta_nabidky"))
                 or den(r["lhuta_nabidky"]) >= mez]

    radky.sort(key=lambda r: (-r["skore"], r.get("lhuta_nabidky") or "9999"))
    if args.limit:
        radky = radky[:args.limit]

    json.dump({"na_vstupu": pred, "po_filtru": po_filtru, "po_dedup": len(radky),
               "cilove_cpv": args.cpv, "zakazky": radky},
              sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == "__main__":
    main()
