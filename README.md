# Secret Stash Extra Catalog (optional)

Separate third-party metadata catalog for Secret Stash Catalogs Updater (SSCU).
Contains only JSON metadata and links to external hosts (1fichier). No game files are hosted here.

Add this URL in SSCU -> Links -> Square Add:
https://raw.githubusercontent.com/MightyPonny/secret-stash-extra-catalog/main/superpsx-commercial.json

Then run Home -> Update catalogs.

Legal: links/metadata only; all titles belong to their respective owners. Use at your own discretion.


## Tools (optional extra code)

`tools/` contains optional Python generators/converters for commercial metadata catalogs
(Archive.org / FPKGi / SuperPSX). They are not part of the clean SSCU app; provided as-is.
`tests/` holds their synthetic-fixture tests (no commercial game data in repo; the catalog JSON
in this repo contains metadata/links only).


## Contributing

One title per line in `superpsx-commercial.json`. Add or fix a title and open a pull request.
