#!/usr/bin/env python3
"""Načte měsíční snapshot ISVZ (ZIP s JSONem) do SQLite s FTS5 indexem.

Granularita tabulky je *část zakázky*, protože lhůta, CPV, místo plnění
i předpokládaná hodnota se u vícečástkových zakázek liší po částech.

Použití: bin/ingest.py data/VZ-10-2026.zip [data/VZ-11-2026.zip ...]
"""
import json
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "zakazky.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS zakazky (
  id              INTEGER PRIMARY KEY,
  id_nipez        TEXT UNIQUE,   -- identifikátor části, např. RVZ2400001353/001
  id_nipez_vz     TEXT,
  id_nastroj      TEXT,          -- identifikátor v NEN/Tender areně, např. N006/24/V00002438
  evid_cislo_vvz  TEXT,
  nazev           TEXT,
  nazev_casti     TEXT,
  popis           TEXT,
  druh            TEXT,
  rezim           TEXT,
  rezim_zdroj     TEXT,          -- ze kterého pole režim pochází (34 % zakázek ho nemá přímo)
  druh_postupu    TEXT,
  stav            TEXT,
  cpv             TEXT,
  cpv_vedlejsi    TEXT,
  nuts            TEXT,
  hodnota_czk     REAL,
  hodnota_zdroj   TEXT,
  lhuta_nabidky   TEXT,
  datum_zahajeni  TEXT,
  pocet_nabidek   INTEGER,
  zadavatel       TEXT,
  ico             TEXT,
  sidlo           TEXT,
  adresa_profilu  TEXT,
  odkaz_na_profil TEXT,
  zdroj_dat       TEXT,
  casova_znacka   TEXT,
  snapshot        TEXT           -- ze kterého měsíčního souboru řádek je
);
CREATE INDEX IF NOT EXISTS ix_cpv     ON zakazky(cpv);
CREATE INDEX IF NOT EXISTS ix_lhuta   ON zakazky(lhuta_nabidky);
CREATE INDEX IF NOT EXISTS ix_ico     ON zakazky(ico);
CREATE INDEX IF NOT EXISTS ix_profil  ON zakazky(adresa_profilu);
CREATE INDEX IF NOT EXISTS ix_rezim   ON zakazky(rezim);

CREATE VIRTUAL TABLE IF NOT EXISTS zakazky_fts USING fts5(
  nazev, nazev_casti, popis, zadavatel,
  content='zakazky', content_rowid='id',
  tokenize="unicode61 remove_diacritics 2"
);
"""

LHUTA_PODANI = "Lhůta pro podání nabídky"


def dt(v):
    """Zkrátí '2024-02-06T07:00:00.0000000' na '2024-02-06T07:00:00'."""
    return v[:19] if isinstance(v, str) else None


def first(*vals):
    for v in vals:
        if v not in (None, "", []):
            return v
    return None


def hodnota(cast, vz):
    """Předpokládaná hodnota v CZK. Vrací (hodnota, zdroj) - chybí u ~60 % zakázek."""
    for obj, keys, zdroj in (
        (cast, ("predpokladana_hodnota_casti_bez_DPH_v_CZK",), "cast_czk"),
        (cast, ("predpokladana_hodnota_casti_bez_DPH", "predpokladana_hodnota_casti_bez_DPH_mena"), "cast"),
        (vz, ("predpokladana_hodnota_bez_DPH_v_CZK",), "vz_czk"),
        (vz, ("predpokladana_hodnota_bez_DPH", "predpokladana_hodnota_bez_DPH_mena"), "vz"),
    ):
        val = obj.get(keys[0])
        if val is None:
            continue
        if len(keys) == 2 and obj.get(keys[1]) not in (None, "CZK"):
            continue  # cizí měna bez přepočtu nepoužíváme
        return float(val), zdroj
    return None, None


def rezim(cast, vz, druh_postupu):
    """Režim zakázky s dovozením. Přímé pole chybí u 34 % záznamů.

    Poslední krok dovozuje režim z druhu zadávacího postupu, ale jen tam, kde to
    plyne ze zákona. Otevřené řízení ani DNS režim neurčují, ty zůstanou prázdné.
    """
    postup = druh_postupu or ""
    if "malého rozsahu" in postup:
        dle_postupu = "Veřejné zakázky malého rozsahu"
    elif "Zjednodušené podlimitní" in postup:
        dle_postupu = "Podlimitní"
    else:
        dle_postupu = None

    for val, zdroj in (
        (cast.get("rezim_casti_verejne_zakazky"), "cast"),
        (vz.get("rezim_verejne_zakazky"), "vz"),
        (vz.get("typ_verejne_zakazky_dle_vyse_predpokladane_hodnoty"), "dle_hodnoty"),
        (vz.get("rezim_dle_volby_zadavatele"), "volba_zadavatele"),
        (dle_postupu, "druh_postupu"),
    ):
        if val:
            return val, zdroj
    return None, None


def lhuta(zp, historie, part_id):
    """Lhůta pro podání nabídky: přednost má aktivní záznam, pak nejpozdější."""
    cands = [
        (1 if l.get("aktivni") else 0, dt(l["datum_a_cas_konce_lhuty"]))
        for l in zp.get("lhuty") or []
        if l.get("druh_lhuty") == LHUTA_PODANI and l.get("datum_a_cas_konce_lhuty")
    ]
    if cands:
        return max(cands)[1]
    best = None
    for h in historie:
        if h.get("identifikator_NIPEZ_ke_kteremu_se_zaznamy_vztahuji") != part_id:
            continue
        for z in h.get("zaznamy") or []:
            if z.get("druh_lhuty") == LHUTA_PODANI and z.get("datum_a_cas_konce_lhuty"):
                key = (h.get("datum_a_cas_zaznamu") or "", dt(z["datum_a_cas_konce_lhuty"]))
                best = key if best is None else max(best, key)
    return best[1] if best else None


def pocet_nabidek(zp):
    for p in zp.get("podane_nabidky_nebo_zadosti_o_ucast") or []:
        if p.get("druh_podanych_nabidek_nebo_zadosti_o_ucast") == "Celkový počet nabídek":
            return p.get("pocet_podanych_nabidek_nebo_zadosti_o_ucast")
    return None


def nuts_kody(*predmety):
    for p in predmety:
        kody = [m["nuts"] for m in (p or {}).get("mista_plneni") or [] if m.get("nuts")]
        if kody:
            return " ".join(sorted(set(kody)))
    return None


def id_nastroje(obj):
    for i in obj.get("identifikatory_v_elektronickem_nastroji") or []:
        if i.get("identifikator"):
            return i["identifikator"]
    return None


def radky(zaznam, snapshot):
    """Rozloží jeden záznam snapshotu na řádky po částech zakázky."""
    vz = zaznam["verejna_zakazka"]
    historie = zaznam.get("historie_lhut") or []
    predmet_vz = vz.get("predmet") or {}

    # Část -> zadávací postup, přes zadavaci_postupy[].zadavaci_postupy_pro_casti[]
    postup_casti, evid_casti = {}, {}
    for zp in vz.get("zadavaci_postupy") or []:
        zadavatele = (zp.get("zadavatel_zadavaciho_postupu") or {}).get("zadavatele") or []
        hlavni = next((z for z in zadavatele if z.get("zadava_zadavaci_postup")), zadavatele[0] if zadavatele else {})
        evid = zp.get("evidencni_cislo_zadavaciho_postupu_ve_vestniku_verejnych_zakazek")
        for c in zp.get("zadavaci_postupy_pro_casti") or []:
            postup_casti[c.get("identifikator_NIPEZ")] = hlavni
            evid_casti[c.get("identifikator_NIPEZ")] = evid

    for cast in vz.get("casti_verejne_zakazky") or []:
        part_id = cast.get("identifikator_NIPEZ")
        zp = cast.get("zadavaci_postup_pro_cast") or {}
        predmet_c = cast.get("predmet") or {}
        zad = postup_casti.get(part_id) or {}
        subjekt = zad.get("subjekt") or {}
        hodn, hodn_zdroj = hodnota(cast, vz)
        rez, rez_zdroj = rezim(cast, vz, zp.get("druh_zadavaciho_postupu"))
        vedlejsi = first(predmet_c.get("vedlejsi_kod_CPV"), predmet_vz.get("vedlejsi_kod_CPV")) or []

        yield {
            "id_nipez": part_id,
            "id_nipez_vz": vz.get("identifikator_NIPEZ"),
            "id_nastroj": first(id_nastroje(cast), id_nastroje(vz)),
            "evid_cislo_vvz": evid_casti.get(part_id),
            "nazev": vz.get("nazev_verejne_zakazky"),
            "nazev_casti": cast.get("nazev_casti_verejne_zakazky"),
            "popis": first(predmet_c.get("popis_predmetu"), predmet_vz.get("popis_predmetu")),
            "druh": first(cast.get("druh_casti_verejne_zakazky"), vz.get("druh_verejne_zakazky")),
            "rezim": rez,
            "rezim_zdroj": rez_zdroj,
            "druh_postupu": zp.get("druh_zadavaciho_postupu"),
            "stav": zp.get("stav"),
            "cpv": first(predmet_c.get("hlavni_kod_CPV"), predmet_vz.get("hlavni_kod_CPV")),
            "cpv_vedlejsi": " ".join(sorted(set(vedlejsi))) or None,
            "nuts": nuts_kody(predmet_c, predmet_vz),
            "hodnota_czk": hodn,
            "hodnota_zdroj": hodn_zdroj,
            "lhuta_nabidky": lhuta(zp, historie, part_id),
            "datum_zahajeni": dt(zp.get("datum_zahajeni_zadavaciho_postupu")),
            "pocet_nabidek": pocet_nabidek(zp),
            "zadavatel": subjekt.get("nazev_subjektu"),
            "ico": subjekt.get("ico"),
            "sidlo": subjekt.get("sidlo"),
            # Tentýž profil se v datech vyskytuje s koncovým lomítkem i bez něj
            # (např. zakazky.spravazeleznic.cz), což by rozpadlo počty na zadavatele.
            "adresa_profilu": (zad.get("adresa_profilu") or "").strip().rstrip("/") or None,
            "odkaz_na_profil": zp.get("odkaz_na_profil"),
            "zdroj_dat": zaznam.get("zdroj_dat"),
            "casova_znacka": dt(vz.get("casova_znacka")),
            "snapshot": snapshot,
        }


def nacti(cesta):
    with zipfile.ZipFile(cesta) as z:
        with z.open(z.namelist()[0]) as f:
            return json.load(f)


def main(cesty):
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    cols = [r[1] for r in con.execute("PRAGMA table_info(zakazky)") if r[1] != "id"]
    sql = f"INSERT OR REPLACE INTO zakazky ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})"

    for cesta in cesty:
        snapshot = Path(cesta).stem
        obsah = nacti(cesta)
        data = obsah["data"]
        davka = [tuple(r[c] for c in cols) for z in data for r in radky(z, snapshot)]
        con.executemany(sql, davka)
        con.commit()
        print(f"{snapshot}: {len(data)} zakázek -> {len(davka)} částí "
              f"({obsah.get('obdobi_od', '?')[:10]} až {obsah.get('obdobi_do', '?')[:10]})")

    con.execute("INSERT INTO zakazky_fts(zakazky_fts) VALUES('rebuild')")
    con.execute("ANALYZE")
    con.commit()
    print(f"celkem v DB: {con.execute('SELECT count(*) FROM zakazky').fetchone()[0]} částí")
    con.close()


if __name__ == "__main__":
    if sys.argv[1:2] in (["-h"], ["--help"]):
        print(__doc__)
        sys.exit(0)
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
