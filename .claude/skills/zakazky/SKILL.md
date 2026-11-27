---
name: zakazky
description: Hledání veřejných zakázek v ČR podle popisu firmy nebo oboru. Použij při /zakazky nebo když uživatel chce najít veřejné zakázky, tendry, výběrová řízení nebo poptávky pro svoji firmu, zjistit kdo v jeho oboru a kraji zadává, nebo si nechat výsledek vyexportovat do Excelu. Spouštěcí fráze „najdi zakázky", „hledám tendry", „veřejné zakázky na", „co se poptává".
---

# Hledání veřejných zakázek

Nástroj pro ad-hoc dotaz z konzole. Uživatel přijde, popíše co firma umí, dostane
seřazený seznam do konzole nebo soubor .xlsx. Žádný cron, žádné ukládané filtry.

Pracovní adresář: `/home/josef-antos/Desktop/verejne_zakazky`

Nástroje: `bin/ingest.py` (snapshot → SQLite), `bin/ted.py` (živý TED),
`bin/profil.py` (živé profily zadavatelů), `bin/slouc.py` (dedup a skóre),
`bin/xlsx.py` (export do Excelu).

## Tři zdroje a co od kterého čekat

| Zdroj | Svěžest | Pokrytí | K čemu |
|---|---|---|---|
| `zakazky.db` (snapshot ISVZ) | **měsíční, 1–8 týdnů starý** | VZMR + podlimitní + nadlimitní, 16 172 částí za měsíc | překlad zadání na CPV, výběr profilů, historie vítězů a počtu nabídek |
| `bin/ted.py` | živé | **jen nadlimitní** | okamžité výsledky s budoucí lhůtou |
| `bin/profil.py` | živé | podlimitní + VZMR | doplní to, co TED nemá — ale jen pro profily, které mu zadáš |

Snapshot **není zdroj výsledků.** Skoro všechny jeho lhůty už uplynuly (v souboru za
říjen 2026 bylo ve stavu „Aktivní/Neukončen" jen 155 částí z 16 172). Je to zaměřovač:
řekne, které profily z 2 017 mají pro zadání smysl. Výsledky k podání dávají TED a profily.

## Limity, které musíš uvést ve výstupu

- TED pokrývá jen nadlimitní zakázky. Podlimitní a VZMR přicházejí z profilů, a ty se
  dotazují jen na vybrané zadavatele — pokrytí tedy není úplné.
- Část zakázek malého rozsahu zadavatelé nezveřejňují vůbec, protože nemusí.
  Stoprocentní pokrytí nemá žádná služba na trhu.
- Profilové XML neuvádí NUTS ani předpokládanou hodnotu. Region se proto filtruje už při
  výběru profilů, ne na jednotlivých řádcích. **Celostátní zadavatelé tím filtrem
  protečou**: vybereš Správu železnic kvůli jedné pražské zakázce a ona ti pošle zakázky
  z Telče a Vyškova. Řeší to výběr profilů podle koncentrace v kraji (krok 2) — a i tak
  u řádků ze zdroje `profil` nikdy netvrď, kde se plní.
- Snapshot má datum. Uveď ho: `select distinct snapshot from zakazky`.

## Postup

### 0. Pochop zadání

Potřebuješ obor nebo činnost a region. Velikost zakázky a typ (stavba / dodávka /
služba) jsou volitelné. Chybí-li obor nebo region, zeptej se celou větou — jinak
nevybereš ani CPV, ani profily. Cokoliv dalšího si odvoď a předpoklad napiš do výstupu.

### 1. Přelož zadání na klíčová slova a CPV — empiricky, ne z paměti

Čeština se skloňuje, takže **vždy prefixy s hvězdičkou**, nikdy celá slova:
`elektroinstalac*`, ne `elektroinstalace`. FTS index má `remove_diacritics 2`, takže
na diakritice nezáleží (`uredni*` najde „ÚŘADU").

Zjisti, jaké CPV zadavatelé u takových zakázek reálně používají:

```bash
cd /home/josef-antos/Desktop/verejne_zakazky
python3 - <<'EOF'
import sqlite3
c = sqlite3.connect('zakazky.db')
m = 'elektroinstalac* OR elektromontaz* OR rozvadec*'   # sem patří tvé prefixy
print('zakázek na klíčová slova:',
      c.execute("select count(*) from zakazky_fts where zakazky_fts match ?", (m,)).fetchone()[0])
for cpv, n in c.execute("""
    select z.cpv, count(*) n from zakazky_fts f join zakazky z on z.id = f.rowid
    where zakazky_fts match ? and z.cpv is not null
    group by 1 order by n desc limit 12""", (m,)):
    print(f'  {cpv} x{n}')
EOF
```

Pak vyber kódy a **šum zahoď**:
- `45000000` („stavební práce") je příliš obecné. Použij ho jen když nic přesnějšího není,
  a tehdy dotaz dožeň klíčovými slovy.
- `09331200` (fotovoltaické panely) vyskakuje u střech i elektra z FVE zakázek. Nech ho jen
  když zadání opravdu zahrnuje FVE.
- Kód, který nesedí k oboru (např. `85300000` u zemních prací), je falešná shoda fulltextu.
  Než ho použiješ, přečti si tři názvy zakázek pod ním a rozhodni.

Ověřený příklad mapování: elektrikář → `45310000`, `45311000`; autoservis → `50110000`,
`50112000`; malování → `45442100`; střechy → `45261910`, `45453000`; IT vývoj → `72261000`,
`72250000`; zemní práce → `45100000`, `45233100`.

### 2. Stáhni živé zakázky

TED (sekundy, bez limitu zdvořilosti):

```bash
python3 bin/ted.py --cpv 45310000 --cpv 45311000 --nuts CZ020 CZ010 --limit 500 > /tmp/ted.json
```

`--cpv` bere i hvězdičku (`'45*'`). Bez `--vse` vrací jen zakázky s budoucí lhůtou, což
je to, co chceš. `--nuts` filtruje po stažení, takže klidně zadej víc krajů.

Profily (**3–6 minut**, řekni to uživateli předem).

Nejdřív si vyber zadavatele, kteří v cílovém kraji skutečně působí. Řazení podle počtu
shod nestačí — celostátní organizace mají v kraji jednu zakázku z dvaceti:

```bash
python3 - <<'EOF'
import sqlite3
c = sqlite3.connect('zakazky.db')
KRAJ = "(nuts like '%CZ020%' or nuts like '%CZ010%')"    # cílové kraje
CPV = "cpv like '4531%'"                                 # cílový obor
for p, v, t, podil in c.execute(f"""
    select z.adresa_profilu,
           sum(case when {KRAJ} then 1 else 0 end) v_kraji,
           count(*) celkem,
           round(100.0 * sum(case when {KRAJ} then 1 else 0 end) / count(*)) podil
    from zakazky z
    where z.adresa_profilu in (select adresa_profilu from zakazky
                               where {CPV} and {KRAJ})
    group by 1 having podil >= 60 order by podil desc, v_kraji desc limit 15"""):
    print(f'{podil:3.0f}%  {v:4}/{t:4}  {p}')
EOF
```

Hranici 60 % drž. Ověřeno na elektru v Praze a Středočeském kraji: IKEM 100 %,
Hlavní město Praha 94 %, Muzeum Prahy 96 %, obec Chotilsko 100 % — proti tomu
Správa železnic 24 %, Ministerstvo obrany 19 %, ASPO 19 %.

Vybrané adresy pak předej jako `--profil`:

```bash
python3 bin/profil.py --profil https://nen.nipez.cz/profil/ikem \
  --profil https://www.tenderarena.cz/profily/HlavniMestoPraha --dny 30 > /tmp/profily.json
```

Zkratka `--ico-ze-dotazu "<SQL podmínka>"` vybere profily sama, ale řadí jen podle počtu
shod, takže krajskou koncentraci neřeší. Použij ji, když o region nejde.

Na co si dát pozor:

- **Nikdy nespouštěj dva `bin/profil.py` současně.** Crawl-delay se drží v rámci procesu;
  dva procesy na `nen.nipez.cz` by limit porušily. Dotazy posílej po sobě.
- Crawl-delay 10 s platí **na host**, a většina profilů je na `nen.nipez.cz`. Patnáct
  profilů na jednom hostu je tedy minimálně 150 s čekání plus čas serveru.
- Velké profily jsou pomalé: Ministerstvo obrany vrací za 7 dní 4,7 MB a trvá to 142 s,
  za 30 dní server spojení zahodí bez odpovědi. Profily nad 800 zakázek v snapshotu se
  proto vynechávají (`--max-velikost`). Skript si navíc rozsah při chybě půlí sám a na
  host má rozpočet 300 s. **Všechny záznamy v `chyby` ve výstupu zmiň**, ať uživatel ví,
  že výsledek není úplný.
- Druhý dotaz na stejné profily téhož dne je okamžitý (cache 6 h v `data/cache/`).

### 3. Sluč, odfiltruj a obodovej

Tohle udělá `bin/slouc.py`. Dedup i skóre jsou dané tabulkou, aby dva stejné dotazy
daly stejné pořadí:

```bash
python3 bin/slouc.py --vstup /tmp/ted.json --vstup /tmp/profily.json \
  --cpv 45310000 45311000 --hodnota-max 3000000 --dny-min 3 > /tmp/vysledek.json
```

`--cpv` jsou cílové kódy z kroku 1 (bodují shodu předmětu), `--hodnota-min` a
`--hodnota-max` rozsah od uživatele, `--dny-min` zahodí zakázky s příliš krátkou lhůtou.

Co skript dělá:

- vyhodí zakázky s prošlou lhůtou, zrušené, dokončené a postupy, kde se nedá přihlásit
  (`Přímé zadání`, `bez uveřejnění`);
- deduplikuje v pořadí `id_nipez` → `evid_cislo_vvz` → `id_ted` → (`ico` + název bez
  diakritiky); u znovu vyhlášené zakázky nechá tu s pozdější lhůtou;
- boduje 0–100: shoda předmětu max 40, lhůta 20, velikost 15, druh postupu 15,
  konkurence u zadavatele 10;
- do `slozky` uloží rozpad bodů s důvodem a do `varovani` rizika (lhůta pod 5 dní,
  chybí předpokládaná hodnota, zadavatel dostává téměř vždy jednu nabídku, neurčený režim).

### 4. Napiš, proč se každá zakázka zobrazuje

Tohle je tvoje práce, ne skriptu. Z `slozky` a `varovani` zformuluj u každé zakázky
jednu větu. Neopisuj body, řekni důsledek: „přesná shoda CPV na elektroinstalace, ale
zbývají tři dny a zadavatel dostává historicky jednu nabídku — pravděpodobně má svého
dodavatele." Výsledek vlož do pole `proc`, aby se dostal do konzole i do Excelu.

### 5. Výstup

Do konzole kompaktní tabulka seřazená podle skóre: skóre, lhůta, režim, hodnota,
zadavatel, název, odkaz. Dlouhé názvy zkrať.

Do Excelu jen když o to uživatel požádá:

```bash
python3 bin/xlsx.py /tmp/vysledek.json -o zakazky.xlsx --list "Elektro Kladno"
```

`bin/xlsx.py` si sloupce vybere sám podle toho, co v datech je; klíče `skore` a `proc`
dává první. Odkazy v `odkaz`, `odkaz_na_profil` a `adresa_profilu` jsou klikatelné.

Nakonec vždy uveď: datum snapshotu, kolik profilů se dotazovalo, které se vynechaly a
proč, a že TED pokrývá jen nadlimitní zakázky. U řádků ze zdroje `profil` připomeň, že
místo plnění v datech není.

## Referenční tabulky

NUTS kraje: `CZ010` Praha · `CZ020` Středočeský · `CZ031` Jihočeský · `CZ032` Plzeňský ·
`CZ041` Karlovarský · `CZ042` Ústecký · `CZ051` Liberecký · `CZ052` Královéhradecký ·
`CZ053` Pardubický · `CZ063` Vysočina · `CZ064` Jihomoravský · `CZ071` Olomoucký ·
`CZ072` Zlínský · `CZ080` Moravskoslezský.

V datech jsou i kratší kódy (`CZ`, `CZ0`, `CZ07`) a `CZZ`/`CZZZZ` pro neurčené místo.
Filtruj prefixem (`nuts like '%CZ02%'`) a řádky s pouhým `CZ` z krajského filtru
nevyhazuj — jde typicky o celostátní plnění.

Režimy v `zakazky.db`: `Nadlimitní` 6 491 · `Veřejné zakázky malého rozsahu` 6 358 ·
`Podlimitní` 2 485 · `Zjednodušený` 253 · prázdné 585.

## Údržba

Nový měsíční snapshot vychází k 5. dni následujícího měsíce:

```bash
cd /home/josef-antos/Desktop/verejne_zakazky
curl -A 'digihood-hlidac-zakazek/0.1 (+digihoodcz@gmail.com)' \
  -o data/VZ-11-2026.zip \
  'https://isvz.nipez.cz/sites/default/files/content/opendata-rvz/VZ-11-2026.zip'
python3 bin/ingest.py data/VZ-11-2026.zip     # přibližně 3 s, přidá se k existujícím
```

Ingest používá `INSERT OR REPLACE` podle `id_nipez`, takže opakované spuštění
téhož souboru nic nezduplikuje.

## Čeho se nedotýkat

- Přílohy zadávací dokumentace (`dokumenty[].url` v profilovém XML) míří na cesty
  `nen.nipez.cz/file?…`, které NEN v `robots.txt` zakazuje řádkem `Disallow: /file*`.
  Nestahuj je automaticky. Rozbor dokumentace není součástí tohoto nástroje.
- `zakazky.gov.cz`, `vestnikverejnychzakazek.cz` ani `dzakazky.cz` nescrapuj, nemají API.
- Hlídač státu má API jen pro komerční licenci; bez smlouvy ho nepoužívej.
