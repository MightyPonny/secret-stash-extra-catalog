# Secret Stash Catalogs Updater (SSCU) — plan

Cel: utrzymywać aktualne katalogi dla Secret Stash 00.13 na PS4 (PKG-Zone + Archive.org)
oraz — w kolejnym etapie — dostarczyć małą apkę fPKG, która sama się aktualizuje i
odtwarza katalogi w `/data/SecretStash/catalogs/`.

Zasady: nic na PS4 ani w Git bez jawnej zgody właściciela; praca lokalna w tym katalogu.

## Decyzje

- Nazwa: Secret Stash Catalogs Updater (SSCU), repo roboczo `secret-stash-catalogs-updater`.
- Backend: GitHub Actions (generowanie katalogów) + GitHub Pages (HTTPS: rejestr/katalogi).
- Klient (apka) = czysty kod bez treści gier/okładek; katalogi = wymienne zewnętrzne JSON-y.
- Okładki: tylko `cover_url` w katalogu; pobierane w runtime z CDN źródła i cache'owane
  lokalnie na PS4; fallback = generyczny placeholder. Brak plików okładek w repo kodu.
- Domyślny katalog: PKG-Zone (homebrew/legal). Archive.org (gry komercyjne) = opcjonalne,
  osobne źródło z minimalnymi faktami (`title_id`, `name`, `version`, `min_fw`, `size`, `url`,
  `cover_url`), bez opisów i binarek.
- Odporność: wiele źródeł (`sources[]`) + manifest do podmiany URL-i + cache lokalny;
  brak automatycznego kasowania katalogów; atomowa podmiana z backupem.

## Etapy

### v0 — fundament lokalny (w toku)
- [x] Pobrać oficjalny walidator `registry_validate.cjs` i `PKG-Zone.json`
      (`sha256 0d6ee8a2ff58e88050cd4357442b765cca1dee47082313ff7813b773a7369a29`).
- [x] Zabezpieczyć dowody archive.org: `tests/fixtures/packages_known.tsv`, `relay-tasks.tsv`.
- [x] Generator katalogu PKG-Zone (normalizacja + walidacja + sha256) —
      `catalog.py`, 6 testów; 231 tytułów, hash `0d6ee8…`.
- [x] Generator katalogu Archive.org z manifestu/fixture (minimalne pola + `cover_url`) —
      `archive_org.py`, 11 testów; `out/catalogs/ArchiveOrg.json` 3 tytuły, hash `7fc104…`.
- [x] Generator statycznego mini-rejestru: `api/registry/catalogs`,
      `api/registry/announcements/`, `api/registry/metadata` (opcjonalnie) —
      `registry.py`, 10 testów; serwer lokalny przetestowany curl-em.
- [x] `sources.json` (lista >1 mirrora do podmiany bez zmian kodu) —
      `registry.build_sources`, `out/registry/sources.json` + `out/sources.json` (2 źródła).
- [x] Testy offline (unittest, mock HTTP) + walidacja oficjalnym `registry_validate.cjs` —
      **46 testów OK**; oba katalogi `ok:true`, 0 błędów.
- [x] Zbudować lokalnie `out/catalogs/*.json` i `out/registry/` (dowód: hashe, rozmiary) —
      PKG-Zone 127869 B (`0d6ee8…`, 231 tytułów), ArchiveOrg 2515 B (`fb888e…`, 5 tytułów,
      okładki `cover_url` z PS Store metadata); `out/registry/api/registry/catalogs` 1357 B.
- [x] CLI (`python3 -m secretstash_updater build|serve`) — `__main__.py`, 7 testów.
- [x] Pobieranie PKG-Zone/archive.org z sieci z ETag/cache i rate-limitem (nie zamulać serwerów) —
      `fetch.py`, 9 testów + live smoke 1 request (PKG-Zone, ETag `222f38…`, bytes=127869,
      hash `0d6ee8…`); cache w `out/.cache/`.

## Wdrożenie na PS4 — 29.12.2026 (lokalne katalogi)

- [x] Backup przed zmianą: `out/ps4-backup/registry.json` (305 B), `cache-registry-list.json` (909 B).
- [x] Utworzenie `/data/SecretStash/catalogs/` (wcześniej nie istniało) i wgranie przez FTP
      `write_file_verified` (atomic + RETR):
      - `/data/SecretStash/catalogs/PKG-Zone.json` — 127869 B, sha256 `0d6ee8a2ff58e880…`
      - `/data/SecretStash/catalogs/ArchiveOrg.json` — 2515 B, sha256 `fb888e7a493a4a42…`
- [ ] Potwierdzenie w UI Secret Stash na PS4 (użytkownik otwiera apkę / restart; lokalne
      katalogi są domyślnie włączone, `local_off: []`).

### v1 — własny URL na GitHub Pages
- [ ] Repo publiczne (Pages na Free wymaga publicznego) + `.nojekyll`; kod może być osobno.
- [ ] Actions codziennie: generacja + walidacja + publikacja `docs/`.
- [ ] Wpisanie `https://<user>.github.io/<repo>` jako „Catalog registry address” w Secret Stash.
- [ ] Test na PS4 (osobna zgoda): lista katalogów, gry/aplikacje, pobranie małego PKG; sprawdzenie
      czy Pages obsługuje ścieżki bez rozszerzenia (fallback: Cloudflare Worker).

### v2 — apka na PS4 (fPKG)
- [ ] Ekran: wersja, ostatnia synchronizacja, źródła, „Update”.
- [ ] Pobieranie `sources.json` + katalogów, weryfikacja hashy, atomowy zapis do
      `/data/SecretStash/catalogs/` z backupem w `/data/SecretStashCatalogsUpdater/`.
- [ ] Reconcile przy starcie: odtworzenie brakujących/zmienionych katalogów (odporne na
      wyczyszczenie przez Secret Stash).
- [ ] Cache okładek lokalnie + placeholder; opcjonalny lokalny mini-rejestr `127.0.0.1`.

### v3 — self-update i mirror
- [ ] GitHub Releases: `SecretStashCatalogsUpdater.pkg` + `update.json` (wersja, URL, sha256).
- [ ] Instalacja nowej wersji przez GoldHEN/BGFT (fallback: ręcznie z Releases).
- [ ] `sources.json` na niezależnym hoście (mirror), podmiana URL-i bez nowej wersji apki.

## TDD (obowiązuje od v0)

Cykl: RED (test najpierw, uruchomiony i czerwony z właściwego powodu) → GREEN (minimalny
kod) → REFACTOR (bez zmian zachowania). Żadnego kodu produkcyjnego bez wcześniejszego
czerwonego testu. Testy offline; oficjalny `registry_validate.cjs` jest niezależnym
strażnikiem formatu.

### Zachowania do przetestowania (kolejność RED)

1. **Generator katalogu v1**
   - przyjmuje surowy PKG-Zone i zwraca katalog przechodzący walidator (format/version,
     count tytułów = 231),
   - wpis Archive.org ma tylko dozwolone pola + `cover_url` (opcjonalne), bez plików
     okładek w danych/katalogu,
   - brak/`is_dark` archive.org → wpis z manifestu nadal powstaje, nie wywala builda,
   - deduplikacja tego samego `title_id` + `version` i stabilny hash.

2. **Mini-rejestr**
   - `GET /api/registry/catalogs?limit=500` zwraca JSON z `items[]`, `limit`, `offset`,
     `metadata`, `time`, `pending`; `?limit=1` zwraca najwyżej 1 element (probe),
   - `GET /api/registry/announcements/` zwraca walidny JSON (nie HTML/404),
   - `GET /catalogs/<name>.json` zwraca plik katalogu z poprawnym hashem,
   - nieznana ścieżka `/api/registry/...` zwraca JSON 404 (app nie dostaje HTML),
   - `sources[]` zawiera >1 źródło/mirror i da się je podmienić bez zmian kodu.

3. **Logika klienta (SSCU)**
   - sync pobiera katalogi z pierwszego działającego źródła, weryfikuje sha256 i zapisuje
     atomowo do `/data/SecretStash/catalogs/` (stary plik zostaje jako backup przy błędzie),
   - reconcile po starcie odtwarza brakujący/zmieniony katalog w `/data/SecretStash/catalogs/`
     (scenariusz: SS wyczyścił katalog),
   - okładka: pobranie z `cover_url` do cache i fallback do placeholdera, gdy URL padnie/brak,
   - self-update: `update.json` z nową wersją + sha256; uszkodzony hash → nie instaluje.

### Kryterium ukończenia v0

`python3 -m unittest discover -s secretstash_updater/tests -v` (0 błędów) oraz
`node` waliduje wygenerowane `out/catalogs/PKG-Zone.json` i `out/catalogs/ArchiveOrg.json`
z wynikiem `ok: true`.

## Nazewnictwo i deduplikacja (29.12.2026)

- Slugi katalogów: `pkgzone-homebrew` (UI: **PKG-Zone Homebrew**), `archiveorg-commercial`
  (UI: **Archive.org Commercial**); pliki `out/catalogs/<slug>.json`.
- Klucz tytułu = Title ID; jeden wpis na Title ID w katalogu; wersje w `game[]`.
- Kolizja nazw przy różnych Title ID → ` [REGION]` (potem ` [TitleID]`); modyfikacje
  współdzielące Title ID z grą → ` [MOD]`.
- `naming.dedupe_catalogs` w CLI; 75 testów OK; walidator oficjalny `ok:true`.
- PS4: usunięte stare `PKG-Zone.json`/`ArchiveOrg.json`, wgrane
  `pkgzone-homebrew.json` (127881 B, `2bb60e56…`) i `archiveorg-commercial.json`
  (322038 B, `c0d2818c…`, 804 gry); `registry.json` `catalogs: []`, `hashes: {}`
  (bez zdublowanego zdalnego PKG-Zone); `catalog-counts` usunięty do przeliczenia.
  Backup: `out/ps4-backup-pre-naming/`.

## Znane ryzyka / uwagi

- Archive.org dziś (29.12.2026) zwracał dla `ps4-fpkg-collection-*` `is_dark: true` i HTTP 403
  na `HEAD`; generator musi obsługiwać objaw i mieć fallback do manifestu/fixture.
- GitHub Pages na Free: publiczne repo; strona Pages jest publiczna także z prywatnego repo
  (prywatne strony tylko Enterprise Cloud).
- Nieznane: czy Secret Stash akceptuje `http://127.0.0.1` i podkatalog na Pages — do testu.
- PSN: GoldHEN/fPKG poza ToS PSN — testy na osobnym koncie/profilu offline.
