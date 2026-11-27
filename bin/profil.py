#!/usr/bin/env python3
"""Stáhne živé zakázky z XML výpisů profilů zadavatelů (§ 11 vyhl. 345/2023 Sb.).

Snapshot ISVZ je měsíční a tedy starý; tenhle skript dává aktuální stav, ale jen
pro profily, které mu zadáte. Výběr profilů je úkol volajícího (typicky dotaz do
zakazky.db podle oboru a kraje) - proto se tu nic necrawluje naslepo.

Respektuje robots.txt každého hostu včetně Crawl-delay (NEN vyžaduje 10 s).
Profily na stejném hostu se stahují po sobě, různé hosty paralelně.

Výstup je JSON na stdout se stejnými názvy polí jako tabulka `zakazky`.

Příklady:
  bin/profil.py --profil https://nen.nipez.cz/profil/MMR --dny 30
  bin/profil.py --ico 66002222 60162694
  bin/profil.py --ico-ze-dotazu "cpv like '4531%' and nuts like '%CZ020%'" --limit 20
"""
import argparse
import concurrent.futures
import hashlib
import html
import json
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "zakazky.db"
CACHE = ROOT / "data" / "cache"
UA = "digihood-hlidac-zakazek/0.1 (+digihoodcz@gmail.com)"
NS = "{urn:cz:isvz:mmr:schemas:vz-z-profilu-zadavatele:v100}"
VYCHOZI_DELAY = 10.0
MIN_OKNO = 4          # nejmenší rozsah ve dnech, na který se dělí neúspěšný dotaz
ODMITNUTI = (429, 503)   # host hlásí přetížení: zastavit, ne opakovat

# Některé portály obsluhuje stejný backend, takže musí sdílet jednu frontu a jeden
# crawl-delay. www.egordion.cz přesměrovává na api.tenderarena.cz; bez tohoto mapování
# by na Tender arenu šlo několik paralelních vláken a vrátila by HTTP 429.
ALIAS_HOSTU = {"egordion.cz": "tenderarena.cz"}


def skupina_hostu(url):
    """Název fronty pro URL: host bez www a sloučený přes ALIAS_HOSTU."""
    host = urllib.parse.urlsplit(url).netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return ALIAS_HOSTU.get(host, host)
LHUTA_PODANI = "lhůta podání nabídky"

_robots = {}


def txt(el, cesta):
    """Text prvního prvku na cestě, nebo None."""
    n = el.find("/".join(NS + c for c in cesta.split("/")))
    return (n.text or "").strip() or None if n is not None else None


def vsechny(el, cesta):
    return el.findall("/".join(NS + c for c in cesta.split("/")))


def pravidla(host):
    """robots.txt hostu: (smí se stahovat?, crawl-delay v sekundách)."""
    if host not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        rp.set_url(f"https://{host}/robots.txt")
        try:
            rp.read()
        except Exception:
            rp = None
        _robots[host] = rp
    rp = _robots[host]
    if rp is None:
        return None, VYCHOZI_DELAY
    delay = rp.crawl_delay(UA) or rp.crawl_delay("*") or VYCHOZI_DELAY
    return rp, float(delay)


def cesta_cache(url):
    return CACHE / (hashlib.sha1(url.encode()).hexdigest() + ".xml")


def je_v_cache(url, cache_hod):
    s = cesta_cache(url)
    return s.exists() and time.time() - s.stat().st_mtime < cache_hod * 3600


def stahni(url, cache_hod, timeout):
    """GET s diskovou cache. Vrací (text, bylo_z_cache)."""
    CACHE.mkdir(parents=True, exist_ok=True)
    soubor = cesta_cache(url)
    if je_v_cache(url, cache_hod):
        return soubor.read_text(encoding="utf-8"), True
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read().decode("utf-8", "replace")
    soubor.write_text(data, encoding="utf-8")
    return data, False


def radky_z_xml(xml_text, adresa_profilu):
    """Rozloží XML výpis profilu na řádky po částech zakázky."""
    root = ET.fromstring(xml_text)
    zadavatel = txt(root, "zadavatel/nazev_zadavatele")
    ico = txt(root, "zadavatel/ico_zadavatele")

    for z in vsechny(root, "zakazka"):
        # Evidenční číslo VVZ je na úrovni zadávacího postupu zakázky.
        evid = next((txt(p, "evidencni_cislo_vvz")
                     for p in vsechny(z, "zadavaci_postupy/zadavaci_postup")
                     if txt(p, "evidencni_cislo_vvz")), None)
        casti = vsechny(z, "casti_vz/cast_zakazky") or [z]

        for cast in casti:
            zp = cast.find(NS + "zadavaci_postup_casti")
            if zp is None:
                zp = ET.Element("x")
            lhuta = next((txt(l, "datum_konce_lhuty")
                          for l in vsechny(zp, "lhuty_zadavaciho_postupu/lhuta")
                          if (txt(l, "druh_lhuty") or "").lower() == LHUTA_PODANI), None)
            vyhra = zp.find(NS + "vybrani_dodavatele/" + NS + "vybrany_dodavatel")
            dokumenty = [
                {"typ": txt(d, "typ_dokumentu"), "url": html.unescape(txt(d, "url") or "")}
                for d in vsechny(zp, "dokumenty/dokument") if txt(d, "url")
            ]

            yield {
                "id_nipez": txt(cast, "id_nipez") or txt(z, "id_nipez"),
                "id_ted": None,
                "id_nastroj": txt(cast, "id_objektu") or txt(z, "id_objektu"),
                "evid_cislo_vvz": txt(zp, "evidencni_cislo_vvz") or evid,
                "nazev": txt(z, "nazev_vz"),
                "nazev_casti": txt(cast, "nazev_casti_vz"),
                "popis": txt(cast, "predmet_casti_vz") or txt(z, "predmet_vz"),
                "druh": txt(cast, "druh_casti_vz") or txt(z, "druh_vz"),
                "rezim": txt(cast, "rezim_casti_vz") or txt(z, "rezim_vz"),
                "druh_postupu": txt(zp, "druh_zadavaciho_postupu"),
                "stav": txt(zp, "stav_zadavaciho_postupu"),
                "cpv": txt(cast, "hlavni_cpv_casti_vz") or txt(z, "hlavni_cpv"),
                "cpv_vedlejsi": None,
                "nuts": None,          # profilové XML místo plnění neuvádí
                "hodnota_czk": None,   # ani předpokládanou hodnotu
                "lhuta_nabidky": lhuta,
                "datum_uverejneni": txt(zp, "datum_uverejneni"),
                "pocet_nabidek": None,
                "zadavatel": zadavatel,
                "ico": ico,
                "adresa_profilu": adresa_profilu,
                "odkaz": adresa_profilu,
                "vitez": txt(vyhra, "subjekt/nazev_subjektu") if vyhra is not None else None,
                "vitezna_cena": txt(vyhra, "smluvni_cena_bez_DPH") if vyhra is not None else None,
                "dokumenty": dokumenty,
                "zdroj_dat": "profil",
            }


def jeden_host(profily, od, do, opt):
    """Stáhne profily jednoho hostu sekvenčně, s pauzou mezi skutečnými requesty.

    Velké profily (Ministerstvo obrany má přes 2 000 zakázek měsíčně) server
    neumí vyexportovat najednou a spojení zahodí bez odpovědi. Rozsah dat se
    proto při chybě dělí na polovinu, dokud neklesne pod MIN_OKNO dní.
    """
    host = urllib.parse.urlsplit(profily[0]).netloc
    rp, delay = pravidla(host)
    vysledky, chyby = [], []
    posledni = None
    zacatek = time.monotonic()

    def get(profil, zacatek_okna, konec_okna):
        """Jeden request; vrací řádky. Volající řeší chyby."""
        nonlocal posledni
        url = (f"{profil.rstrip('/')}/XMLdataVZ"
               f"?od={zacatek_okna.strftime('%d%m%Y')}&do={konec_okna.strftime('%d%m%Y')}")
        if rp is not None and not rp.can_fetch(UA, url):
            raise PermissionError("robots.txt zakazuje")
        if posledni is not None and not je_v_cache(url, opt.cache_hod):
            cekej = delay - (time.monotonic() - posledni)
            if cekej > 0:
                time.sleep(cekej)
        data, z_cache = stahni(url, opt.cache_hod, opt.timeout)
        if not z_cache:
            posledni = time.monotonic()
        return list(radky_z_xml(data, profil))

    def nacti(profil, zacatek_okna, konec_okna):
        """Stáhne okno; při chybě ho zkusí po polovinách."""
        try:
            return get(profil, zacatek_okna, konec_okna)
        except (PermissionError, ET.ParseError) as e:
            chyby.append({"profil": profil, "chyba": str(e)})
            return []
        except urllib.error.HTTPError as e:
            if e.code in ODMITNUTI:
                raise          # řeší volající: zastaví celý host, neopakuje
            chyby.append({"profil": profil, "chyba": f"HTTP {e.code}"})
            return []
        except Exception as e:
            dny = (konec_okna - zacatek_okna).days + 1
            if dny <= MIN_OKNO:
                chyby.append({"profil": profil,
                              "okno": f"{zacatek_okna} až {konec_okna}",
                              "chyba": f"{type(e).__name__}: {e}"})
                return []
            stred = zacatek_okna + timedelta(days=dny // 2 - 1)
            return (nacti(profil, zacatek_okna, stred)
                    + nacti(profil, stred + timedelta(days=1), konec_okna))

    for i, profil in enumerate(profily):
        if time.monotonic() - zacatek > opt.max_sekund:
            chyby.append({"profil": profil, "chyba": "vynecháno: vyčerpán časový limit hostu",
                          "vynechano_profilu": len(profily) - i})
            break
        try:
            vysledky += nacti(profil, od, do)
        except urllib.error.HTTPError as e:
            # Server odmítá další požadavky. Opakovat by znamenalo zatěžovat ho dál,
            # takže se zbytek profilů na tomhle hostu vynechá.
            po = (e.headers or {}).get("Retry-After")
            chyby.append({"profil": profil,
                          "chyba": f"HTTP {e.code}: host odmítá další požadavky"
                                   + (f", Retry-After: {po}" if po else ""),
                          "vynechano_profilu": len(profily) - i})
            break

    return vysledky, chyby


def profily_z_db(ica, dotaz, limit, max_velikost):
    con = sqlite3.connect(DB)
    if ica:
        q = ("select distinct adresa_profilu from zakazky where ico in (%s) "
             "and adresa_profilu is not null" % ",".join("?" * len(ica)))
        return [r[0] for r in con.execute(q, ica)], []
    # Nejdřív profily s nejvíc shodami, při stejném počtu ty menší.
    #
    # Obří profily se vyřazují úplně. Ministerstvo obrany má přes 2 000 zakázek
    # měsíčně, export mu trvá minuty a server ho u delších rozsahů vůbec nedokončí;
    # kvůli dvěma relevantním zakázkám by spolkl celý rozpočet hostu a pět malých
    # profilů by se vynechalo. Vyřazené se vracejí zvlášť, aby o nich uživatel věděl.
    q = (f"select z.adresa_profilu, count(*) n, "
         f"(select count(*) from zakazky v where v.adresa_profilu = z.adresa_profilu) celkem "
         f"from zakazky z where ({dotaz}) and z.adresa_profilu is not null "
         f"group by 1 order by n desc, celkem asc")
    vybrane, velke = [], []
    for profil, n, celkem in con.execute(q):
        if celkem > max_velikost:
            velke.append({"profil": profil, "chyba": f"vynecháno: profil má {celkem} "
                          f"zakázek za měsíc, strop je {max_velikost} (--max-velikost)"})
        elif len(vybrane) < limit:
            vybrane.append(profil)
    return vybrane, velke


def main():
    a = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--profil", action="append", default=[], help="Adresa profilu. Opakovatelné.")
    a.add_argument("--ico", nargs="+", default=[], help="IČO zadavatele, profil se dohledá v zakazky.db.")
    a.add_argument("--ico-ze-dotazu", help="SQL podmínka nad tabulkou zakazky pro výběr profilů.")
    a.add_argument("--limit", type=int, default=25, help="Max. profilů z --ico-ze-dotazu (výchozí 25).")
    a.add_argument("--dny", type=int, default=30, help="Okno zpět ve dnech (výchozí 30, max 366).")
    a.add_argument("--cache-hod", type=float, default=6, help="Platnost diskové cache v hodinách.")
    a.add_argument("--timeout", type=float, default=180,
                   help="Timeout jednoho requestu v sekundách (výchozí 180).")
    a.add_argument("--max-sekund", type=float, default=300,
                   help="Časový rozpočet na jeden host v sekundách (výchozí 300).")
    a.add_argument("--max-velikost", type=int, default=800,
                   help="Vynechat profily s víc než N zakázkami v snapshotu (výchozí 800).")
    a.add_argument("--vse", action="store_true", help="Vrátit i zakázky s prošlou lhůtou.")
    args = a.parse_args()

    if args.dny > 366:
        sys.exit("XMLdataVZ dovoluje rozsah nejvýš 366 dní.")

    z_db, velke = ((profily_z_db(args.ico, args.ico_ze_dotazu, args.limit, args.max_velikost))
                   if args.ico or args.ico_ze_dotazu else ([], []))
    profily = list(dict.fromkeys(p.rstrip('/') for p in args.profil + z_db))
    if not profily:
        sys.exit("Nebyl zadán žádný profil (--profil, --ico nebo --ico-ze-dotazu).")

    do = date.today()
    od = do - timedelta(days=args.dny)

    po_hostech = defaultdict(list)
    for p in profily:
        po_hostech[skupina_hostu(p)].append(p)

    radky, chyby = [], list(velke)
    skupiny = list(po_hostech.values())
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(skupiny)) as ex:
        for r, ch in ex.map(lambda ps: jeden_host(ps, od, do, args), skupiny):
            radky += r
            chyby += ch

    if not args.vse:
        dnes = datetime.now().isoformat(timespec="seconds")
        # Podat lze tam, kde lhůta ještě neuplynula. Zakázky bez lhůty (dynamické
        # nákupní systémy, rámcové dohody) projdou jen pokud je postup zahájen.
        radky = [r for r in radky
                 if (r["lhuta_nabidky"] >= dnes if r["lhuta_nabidky"]
                     else (r["stav"] or "") == "zahájen")]

    json.dump({"profilu": len(profily), "hostu": len(po_hostech),
               "od": od.isoformat(), "do": do.isoformat(),
               "zakazek": len(radky), "chyby": chyby, "zakazky": radky},
              sys.stdout, ensure_ascii=False, indent=1)
    print()


if __name__ == "__main__":
    main()
