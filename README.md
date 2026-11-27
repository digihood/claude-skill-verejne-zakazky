# Hledání veřejných zakázek z konzole

Ad-hoc nástroj: popíšeš, co firma umí a kde, dostaneš seřazený seznam zakázek, na které
se lze ještě přihlásit — do konzole nebo do souboru `.xlsx`.

Žádný server, žádná databáze kromě jednoho SQLite souboru, žádné závislosti nad rámec
standardní knihovny Pythonu. Řízení dotazu dělá Claude přes skill `zakazky`.

## Spuštění

V Claude Code v tomto adresáři:

```
/zakazky elektroinstalace, Praha a Středočeský kraj, do 3 mil. Kč
/zakazky autoservis, Moravskoslezský kraj
```

Dotaz na profily zadavatelů trvá 3–6 minut, protože `robots.txt` na NEN vyžaduje
mezi požadavky 10 sekund. Opakovaný dotaz tentýž den je okamžitý z cache.

## Zdroje dat

| Zdroj | Svěžest | Pokrytí |
|---|---|---|
| Open data ISVZ, měsíční ZIP (CC0) | měsíční, 1–8 týdnů staré | VZMR + podlimitní + nadlimitní |
| TED API v3 (bez klíče) | živé | jen nadlimitní |
| XML výpisy profilů zadavatelů, § 11 vyhl. 345/2023 Sb. | živé | podlimitní + VZMR |

Měsíční snapshot slouží jako **zaměřovač**, ne jako zdroj výsledků — jeho lhůty už
uplynuly. Říká, kteří zadavatelé v daném oboru a kraji poptávají; živé zakázky pak
přijdou z TED a z profilů těch zadavatelů.

Pokrytí není a nemůže být úplné: část zakázek malého rozsahu zadavatelé nezveřejňují,
protože nemusí.

## Nástroje

| Soubor | Co dělá |
|---|---|
| `bin/ingest.py` | měsíční ZIP z ISVZ → `zakazky.db` (SQLite + FTS5), ~3 s |
| `bin/ted.py` | živý dotaz na TED podle CPV, textu a kraje |
| `bin/profil.py` | živé zakázky z XML profilů; respektuje `robots.txt` a crawl-delay |
| `bin/slouc.py` | deduplikace a skóre 0–100 podle pevné tabulky |
| `bin/xlsx.py` | export do `.xlsx` (zápis OOXML přes `zipfile`, bez openpyxl) |
| `.claude/skills/zakazky/SKILL.md` | postup pro Claude: zadání → CPV → dotazy → výstup |

Každý skript má `--help`.

## Údržba

Nový snapshot vychází k 5. dni následujícího měsíce:

```bash
curl -A 'digihood-hlidac-zakazek/0.1 (+digihoodcz@gmail.com)' \
  -o data/VZ-11-2026.zip \
  'https://isvz.nipez.cz/sites/default/files/content/opendata-rvz/VZ-11-2026.zip'
python3 bin/ingest.py data/VZ-11-2026.zip
```

Ingest je idempotentní (`INSERT OR REPLACE` podle `id_nipez`), takže opakované spuštění
téhož souboru nic nezduplikuje. Snapshoty se kumulují a sloupec `snapshot` říká, odkud
řádek je.

## Pravidla pro cizí servery

- Dodržuje se `robots.txt` včetně `Crawl-delay` (NEN vyžaduje 10 s). Limit platí na host
  a drží se v rámci procesu, takže **dva `bin/profil.py` současně běžet nesmí.**
- `User-Agent` obsahuje kontakt.
- Přílohy zadávací dokumentace se nestahují: míří na cesty `nen.nipez.cz/file?…`, které
  NEN zakazuje řádkem `Disallow: /file*`.
- `zakazky.gov.cz`, `vestnikverejnychzakazek.cz` ani `dzakazky.cz` se nescrapují, nemají
  veřejné API. Hlídač státu má API jen pro komerční licenci.

## Co tu není

Cron, e-mailové upozornění, webová aplikace, platby, kanban ani rozbor zadávací
dokumentace. Nástroj se spouští ručně a vrací seznam.
