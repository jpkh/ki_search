# KI-Search — Component Search for KiCad

![KI-Search dialog](assets/ki_search_UI.png)

A KiCad PCB-editor plugin that searches a local SQLite components database
directly inside pcbnew. Click a supplier part number in the results to open
its page on the supplier's site (LCSC or DigiKey).

## Version 1.1.8 - offline cache test (2026-12-27)

- Remote mode retains an internal per-user **read-only cache** of the inventory
  search/BOM projection (not a backup of the full server SQLite database).
- Startup, a 30-second timer, refresh after writes, and the **Refresh offline copy**
  button in Settings verify the remote source. New server versions support lightweight
  conditional snapshot revisions; older servers return the full projection.
- Validated snapshots are replaced atomically only on changes; last verified
  time is stored separately. Search and BOM checking work without the network.
  OFFLINE / READ ONLY is explicit; imports, receiving and inventory mutation
  remain server-only, never queued or redirected to the original local database.
- Cache storage is internal to the persistent per-user settings directory
  (cache/), separate from PCM installation and from the user's local DB.
  No credentials, editable revision states or imported CSV contents in cache.
- New server revision endpoint is backward compatible; installation on the
  existing inventory server is a separate deployment step.

## Version 1.1.8 - local test fixes (2026-12-27)

- Enter the API token directly in Settings (masked; optional Windows-encrypted persistence).
- Test Connection retrieves remote storage locations and enables editing only with a write token.
- Settings mouseover hints and example-only URL placeholder.
- Refresh local storage locations immediately on folder selection. Missing or
  invalid components.db is flagged; creation requires explicit confirmation.
- Requires a running compatible inventory server, not the HTTP symbol library.
- Editable footprint alias table; full original KiCad ID if no alias is set.
- No version bump, live inventory write API or server deployment.

Earlier 1.1.8 test features:

- Local SQLite or authenticated read/write remote inventory test mode.
- Trusted part footprint metadata and compact searchable footprint picker.
- PCB Editor BOM review and explicitly confirmed schematic field writeback.
- No footprint, value, wiring or routing changes from BOM review.
- Verified on Windows with KiCad 10.0.5; older KiCad and other operating
  systems have not been retested for this build. The standalone launcher and
  development server remain source-repository tools, outside the PCM ZIP.

## Features

- Full-text search across LCSC part number, manufacturer part number,
  manufacturer, package, description, order quantity and prices.
- Press **Enter** in the search box to search.
- Info line under the results: total components in the DB, database location,
  and date/time of the last import.
- Import supplier CSV files straight from the dialog (LCSC and DigiKey;
  Mouser planned). Multi-select up to 5 files; the supplier is
  auto-detected from the CSV header/file name, and a results dialog shows
  per-file lines processed, added, skipped and warnings. Imported files are
  archived in `cvsdone/` next to the DB.
- Results in a list with the supplier part number as a clickable link
  (opens the LCSC or DigiKey search page, matching the row's supplier).
- Optional row tooltip showing which CSV file a component came from
  (toggled in Settings).
- Settings dialog: choose which columns are visible and set a custom
  database path.
- Database lives outside the plugin package (your documents folder).
- Storage location (LOC column): shows a component's storage bin code
  (e.g. `R01`, `B02`, `BU3`), or `+++` when none is set. Right-click a
  result row and choose **Edit Location…** to pick a code from the static
  list, or clear it.
- **Split Quantity...** on a result row divides an imported quantity into
  two independently locatable physical lots. The original keeps its location;
  the new lot starts unassigned. Supplier details, order provenance and unit
  price are copied, and the original extended price is split proportionally.
  The combined quantity and extended price remain unchanged. For example,
  split 1,000 from 11,000 to retain a 10,000-piece reel plus a 1,000-piece bag.
  Assign the two locations with **Edit Location.**; no new purchase is recorded.

## Importing data

In the dialog choose **Import CSV…** and pick one or more CSV files
(max 5 per batch). The supplier format is auto-detected per file from the
CSV header (falling back to the file name); the supplier radio acts as a
fallback when nothing can be detected. Supported formats are the LCSC and
DigiKey order exports. After the import a results dialog shows, per file:
lines processed, rows added, rows skipped (with reasons), currency and
warnings. Rows without a supplier part number are skipped as a safety
measure.

Imported files are archived in a `cvsdone/` folder inside the active database
folder (created automatically). Every imported row remembers which file it
came from through an internal import number (not shown in the UI);
re-importing the same file — even renamed — is rejected. Prices keep their
currency: `€` in the price fields is treated as EUR, anything else as USD.

## Standalone inventory server (migration preview)

Server source, Linux systemd and Windows SCM installer scripts, initial
transactional write API and token setup instructions are in
[server/README.md](server/README.md). Build the separate server installer
ZIP using `python server/build-package.py --out server/dist/ki-search-server-preview.zip`.
The server package is independent from the PCM plugin and does not contain
any inventory DB or keys. Read-only is the default; v3 write preview is opt-in
on a separate test copy. The new v1.1.8 test client supports v3 updates, CSV import and QR receiving.
Production central cutover remains subject to real workstation acceptance.

## Remote inventory preview (development)

Settings offers Local SQLite (the default, preserving the existing path) or
Remote inventory API (server). Test Connection checks the API version,
authentication and database. A read token offers search and BOM review; a write
token enables CSV imports, locations, splitting, trusted footprints, aliases
and LCSC QR receiving. A connection failure never switches to local mode automatically; the dated internal cache is read-only.

The read-only development server is separate from KiCad's HTTP symbol library.
Run `tools/inventory-server.py --db <snapshot file>` with
`KI_SEARCH_REMOTE_TOKEN` set on the server. In Settings enter
`http://127.0.0.1:18766` and paste the matching token in the masked API token
field; Test Connection loads the location list if the server supports
`/v2/locations`. Click OK to retain the token in memory for that exact server
until the application exits. No token is written to JSON. An environment
token remains an optional CLI fallback. Remote locations are read-only;
older API v2 servers may support search but not the location list.
The development server binds to loopback only. No live database
migration or server deployment is included. Remote HTTP for private IPs must be
explicitly enabled and is intended for a trusted private tunnel; use HTTPS
otherwise. The API does not expose a SQL execution endpoint. A transactional
write API, authentication/deployment and offline-backup workflow remain future
work.

## Footprint metadata

The Footprint column shows a compact user-editable display alias if one is
defined for the exact KiCad library/footprint ID. Standard chip passive
aliases are seeded in a separate footprint_aliases table. Right-click a
mapped row and select Edit Footprint Display Name to change it for every
part using that ID, or clear the alias to display the full original ID.
The full ID is always retained for matching, copy, edit, BOM and hover
tooltips, even when CSV-source tooltips are disabled. Alias searches are
supported; the remote inventory API exposes aliases read-only.
The picker lists the exact KiCad original name and editable Short name in
two alphabetically sorted columns. Double-click Short name to edit only
the alias, or the original name to select a footprint. The filter also
matches aliases. Alias editing is explicit and independent of assignment.

Known standard packages and manually verified assignments can be edited: Double-click the
Footprint cell or right-click Edit Footprint to open a searchable picker of
used and locally configured KiCad footprints (global libraries, including
custom native libraries). The default shortlist contains used IDs and up to
24 package-name suggestions; All libraries is explicit. Filter instantly,
with prefix matches before substring matches. Library names are cached only
in memory and invalidated by directory changes. Preselect the current ID,
select an unverified candidate explicitly, paste an exact ID, or clear it.
Only confirmation changes the mapping, and unchanged OK is a no-op. Right-click
also copies the full ID; all lots of the same supplier PN, manufacturer
and MPN share the mapping. Uncertain supplier CAD candidates stay review-only
(blank assigned footprint), with evidence in the tooltip. No purchase-table
columns are changed. Settings can hide the new column.

The inventory API v2 includes footprint metadata; the preview server also
serves compatible v1 search results to older clients. V3 writes require an authorized write token and separate staging server.

Use `tools/import-footprint-review.py --db <file> --review <csv>
--footprint-root <installed KiCad footprints>` to check a private review export.
Dry-run is default. `--apply --backup <new backup file>` validates current
part identities, checks the installed standard footprints, preserves existing
metadata/manual assignments, and checks purchase data and backup consistency.
No private inventory data or mapping CSV belongs in this repository.

## Database

The plugin expects a SQLite database at:

```
<USER_DOCS>/KiCad/ki-search/components.db
```

with a table `components` containing the columns:

`lcsc_part_number`, `manufacture_part_number`, `manufacturer`, `package`,
`description`, `order_qty`, `unit_price`, `order_price`, `location`

## Installation

Via the KiCad Plugin and Content Manager (PCM): search for **KI-Search**, or
use **Install from File…** with a release zip from
[GitHub Releases](https://github.com/jpkh/ki_search/releases).

## Usage

Open a board in the PCB editor and click the KI-Search toolbar button, enter a
search term and press **Enter** (or click **Search**). Double-click a part
number to open it on the matching supplier's site (LCSC or DigiKey).
**Settings…** controls the visible columns and database path.

**Scan QR…** opens the bag scanner dialog: one text area keeps the focus for
the scanner/keyboard (scans and prompt answers are typed there, results are
appended to the same box), a location pulldown on the right chooses where all
following scans go, and a **Dry run** checkbox previews without writing.
The same matching logic as `tools/qrscan-add.py` (shared in
`plugins/qrscan_core.py`): one bag = one row, already-marked rows are skipped,
overwrites and uncertain scans ask before changing anything, and a timestamped
backup of the database is made before the first write.

## Standalone window (no PCB Editor)

Double-click `tools/ki-search.cmd` on Windows (KiCad 10 bundled Python),
or run `python tools/ki-search.py` from an environment with wxPython.
The launcher uses the same search UI including lot splitting, import,
QR scanning and locations. It reuses the latest installed KI-Search options
file in Documents/KiCad, so the configured database is shared. If none
is found, set the database folder in Settings. Use `--settings PATH` to
select an options JSON explicitly or `--search PART` for a quick search.
Set `KI_SEARCH_PYTHON` to the full Python executable path if needed.

## Tools

`tools/processcvs-new.py` bulk-imports supplier CSV files into the database
from the command line (no KiCad needed). It imports oldest first, ordered by
the datecode in the file names, and archives processed files in `cvsdone/`:

```sh
python tools/processcvs-new.py -inDir C:\Temp\comp\cvs -outDir C:\Temp\comp
```

It can also repair missing prices from the CSV history
(`--dry-run` previews without changes):

```sh
python tools/processcvs-new.py -outDir C:\Temp\comp --rescan --dry-run
python tools/processcvs-new.py -outDir C:\Temp\comp --rescan
```

`tools/qrscan-add.py` assigns a storage location to components by scanning the
QR codes on LCSC bags (no KiCad needed). Point it at a location code, scan
away, type `exit` when done. It parses the `pc:`/`pm:` fields and matches the
part **by product code + order number + quantity** against the imports table,
so one bag equals exactly one database row — rows from other orders or with a
different quantity are never touched. Rows already at the target location are
skipped with a note; overwriting a different location asks for confirmation.
When no exact order/qty match exists (e.g. old bags whose QR order field
reads `GB…` instead of `WM…`), the candidate rows are listed with the
quantity-matching one(s) first and marked `*`, and you pick the matching
row by its number (or `N` for none). A timestamped backup of the database
is made before the first write; `--dry-run` previews without changing
anything and `--yes` auto-selects every proposal:

```sh
python tools/qrscan-add.py R15 --db C:\Users\jpkh\Documents\KiCad\ki-search\components.db
python tools/qrscan-add.py R15 --dry-run --db C:\Users\jpkh\Documents\KiCad\ki-search\components.db
```

The database path defaults to `Documents/KiCad/ki-search/components.db`, the
same database the plugin uses, so `--db` can be omitted.

## BOM review (development)

In PCB Editor, open KI-Search and click **BOM**. Standalone mode hides the
button. The checker reads fitted footprints from the current board (excluding
DNP and exclude-from-BOM attributes), groups like components and multiplies
required quantities by the requested board count. Exact supplier IDs and MPNs
are matched first; resistors, ceramic capacitors and inductors use explicit
nominal value, standard package size and, for capacitors, specified voltage.
Inductor current, DCR, type and land pattern need verification. For other
component families (including ICs, LEDs, diodes, transistors, crystals,
connectors, switches and custom footprints), review-only candidates use model,
family, frequency, package or verified footprint evidence. They are never
confirmed electrical matches. Suggestions are
not approval of electrical interchangeability. Select a row to inspect all
candidates, estimated located quantities and unlocated purchase records.

The saved schematic is also checked with a temporary KiCad XML netlist export
if the CLI and matching schematic are available. Missing or differing footprint
assignments are warnings only. Unsaved schematic changes are not visible.
Main Search and BOM candidate search recognize exact passive values, e.g.
`0R 0402`, `100nF 0603`, `1.5uH 1008`; value and size can appear in either
order. Multiple terms must all match; explicit wildcards remain available.
The candidate picker displays separate sortable supplier, manufacturer, MPN,
package, footprint, located/unlocated and description/evidence columns, plus
quick-insert symbols. Resize picker columns to keep preferred widths between
openings. Typing in either picker immediately searches all inventory, not
just the suggested candidates; the All inventory checkbox controls scope.
Search matches the original purchase lots before deduplicating part identities;
minor singular/plural description variants no longer hide matching inventory.
Material lot metadata differences are displayed as warnings, and known
incompatible passive values/packages/ratings block writeback.
Fixed-output LDO review requires regulator-type and output-voltage evidence;
SOT-25/SOT-23-5 are coarse package-family aliases, not verified footprints.
`LDO 0.9V` or `LDO 900mV` searches known output voltage, not input rating.
Click a report column header to sort, click again to
reverse. Sorting retains row identity in search, BOM, footprint and location
pickers. Single-term wildcard supplier/MPN browsing remains unchanged.

Searching and suggestions are read-only. Double-click a BOM row to choose an
inventory candidate, or, if there are no candidates or only review candidates, open the same manual
search as **Find other part**. Selections and exclusions are staged in memory
for the same saved PCB and inventory source, and restored if the BOM dialog
is closed/reopened within the same PCB Editor process. An early warning
identifies an open/locked schematic. Close BOM and KI-Search, close the
schematic, then reopen BOM without exiting PCB Editor. Changed board groups
or inventory identities require reselection; **Discard draft** clears all.
Drafts are not stored on disk and do not survive PCB Editor exit. **Preview / apply to schematic...** lists exact field
changes and requires confirmation. Procurement writeback updates only MPN, manufacturer
and LCSC/DigiKey/Mouser purchasing fields in the saved schematic. To exclude
test points or other non-purchased board features, select their BOM row and
click **Exclude from BOM**. All references on the row are staged, not removed
until you confirm **Preview / apply to schematic...** and synchronize with F8.
**Clear selection** cancels a staged exclusion. Only the native `in_bom` flag
is changed, never DNP or on-board flags. The symbol stays fitted on the board.
Neither action changes footprints, values, net connections, the PCB or inventory. Definite
passive package/value/voltage conflicts, known regulator output/type conflicts,
stale metadata, open schematic locks,
missing UUID links, reused sheets and multi-unit references block the write.
The project-local backup directory is verified before replacement, and native
KiCad netlist exports before/after the update must agree outside the requested
fields. After successful application, reopen the schematic and use F8 with
"Update footprint fields from symbols" enabled. Remote inventory never falls
back to the local file. This is development source, not a released package.

## License

GPL-3.0 — see [LICENSE](LICENSE). Copyright (c) 2026 Jani Hirvinen.
