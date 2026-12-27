# KI-Search inventory server — migration preview

The server is separate from the KiCad PCM plugin. It does not need KiCad,
wxPython, a graphical session, or Internet access after installation.
Python **3.10+** (including SQLite) is the only runtime dependency.
No pip packages are required. The Windows and Linux installers check Python,
can invoke the native package manager with the explicit install-Python flag,
copy the runtime, create a private database snapshot, generate API keys, and
optionally configure a service. The source database is never overwritten.

## State and limits

- The KiCad HTTP symbol catalog is a separate read-only service. The
  new inventory preview is paused until JP completes testing.
- **Default: read-only**, v1/v2 compatible with read-only KI-Search clients: status,
  search, storage locations and footprint aliases.
- **Opt-in staged write prototype:** API v3 supports lot location, lot split,
  location creation/update/disable, exact footprint assignment and alias edit.
  Separate write token; one SQLite transaction per request, optimistic
  revisions, replay-safe UUID request IDs, quantity/price conservation and
  online backups. Acts only on a separate server copy.
- **Client integration complete in the v1.1.8 test build:** main search, BOM review,
  location editing/management, splitting, footprint assignment/aliases, LCSC and
  DigiKey CSV import, LCSC QR receiving. CSV content and duplicate keys commit
  together; the original client file remains untouched. Each server lot gets a
  stable UUID at initialization/insertion. No consumption accounting (DFMES owns
  that). Real multi-workstation acceptance and production cutover are pending.
- Native service start/stop/boot checks on real Windows and Linux service
  accounts remain necessary. Installer defaults to preparation only.

## Package

Source checkout: `server/` relative to ki_search repo root.
Build standalone installer archive with:

```sh
python3 server/build-package.py --out server/dist/ki-search-server-preview.zip
```

Archive includes three shared pure-Python modules from `plugins/` under
`runtime/`, no database, keys, private files or PCM plugin installation.
Build output ignored by Git. Both installers can also run from source checkout.

## Linux (systemd or console)

On Debian/Ubuntu or Fedora/RHEL-based hosts with systemd. Run as intended
non-root server account, not root. The source must have current KI-Search
schema (open in plugin first). Choose a **fresh** installation directory
on local disk, not a Dropbox-synced location.

```sh
bash install-linux.sh --source /path/to/clean-components.db \
  --install-dir /home/myuser/components/ki-search-preview \
  --install-python-if-missing
```

Prepares and checks a private separate copy. Add `--install-service` at
initial installation to enable a systemd system service under invoking
non-root user at boot and start it (sudo required). No login/linger required.
Does not replace existing service/directory. Optional dependency flag invokes
apt/dnf if Python missing; if OS can't provide 3.10+, install compatible
Python first.

To test a private VPN interface (example only), add
`--bind 10.10.0.1 --allow-private-http --port 18766`. Default:
`127.0.0.1:18766`. No wildcard, public bind or firewall changes.

```sh
python3 /home/myuser/components/ki-search-preview/app/inventory_server.py \
  serve --data-dir /home/myuser/components/ki-search-preview/data
sudo systemctl status ki-search-inventory
sudo systemctl stop ki-search-inventory
sudo systemctl disable ki-search-inventory
```

Use foreground OR service, not both.

## Windows (SCM service or console)

PowerShell from extracted ZIP or this folder. For service installation use
an elevated shell and an all-users Python (e.g. Program Files, accessible to
LocalService). Explicit flag optionally installs machine-scope Python 3.12
using WinGet on supported Windows. If WinGet unavailable, install Python
from python.org for all users and pass exact `-PythonExe`. No pip dependencies.

```powershell
.\install-windows.ps1 -SourceDb 'C:\path\components.db' -InstallDir 'C:\ProgramData\KI-Search\InventoryPreview' -InstallPythonIfMissing
```

Add `-InstallService` at initial install to create SCM service
`KI-SearchInventory` (LocalService, not LocalSystem), automatic startup and
restart on failure. Private ACLs before generating token/data, service code
read-only and data writable only in staged write mode. Native ctypes SCM
adapter. No inbound firewall rule. If using private VPN address, also
provide `-Bind '10.10.0.1' -AllowPrivateHttp -Port 18766` (example).

```powershell
Get-Service KI-SearchInventory
Stop-Service KI-SearchInventory
Set-Service KI-SearchInventory -StartupType Disabled
```

Console mode: installer prints Python serve command.
Run `check --data-dir <data dir>` only with server stopped; it checks bind.

## API token and client settings

Installers generate random private keys in new server data directory:

- `data/read-token.txt` — use for KI-Search v1.1.8 Remote settings.
- `data/write-token.txt` — only created with `--enable-write`/ `-EnableWrite`.
  Separate key for v3 staged writes. Keep private.

On Linux open read-token.txt as the intended server user. On Windows open
the same file locally (elevated for service installation, since it is in a
protected directory). Transfer tokens securely to trusted clients; paste
in masked Settings field. Use the write token for editable test mode. Settings
persist outside PCM; optionally remember tokens on Windows via DPAPI (other
OSes use session-only tokens). Never place tokens into
chat, repo, Dropbox, HTTP URLs or logs. Base URL examples:

- Same host: `http://127.0.0.1:18766`
- Approved private VPN IP: `http://10.10.0.1:18766` (example)
  with trusted private network option enabled.

HTTP itself is not encrypted. Use only loopback or encrypted trusted VPN.
Public/wildcard binds unsupported. Restrict firewall rules to trusted VPN
interface/subnet explicitly. For lost/rotated token, stop service, replace
the appropriate token file with a securely generated random URL-safe 32-byte
token (preserve ACL/mode, do not log it), restart and update clients.
Tokens never regenerate automatically on service restart.

## Staged v3 read/write API

Enable writes only on a fresh **test copy** via explicit flag. Not the
production master. V1/v2 remains compatible and read-only; v3 is separate. New v3 clients use the
write token to enable mutating controls; read tokens preserve read-only UI.

- GET /v3/capabilities: supplied token's write capability and supported actions.
- GET /v3/search?q=<term>: rows, revisions, known footprints and aliases in one SQLite read snapshot.
- GET /v3/locations: location rows plus revisions.
- GET /v3/qr-candidates?pc=<part>&pm=<mpn>: LCSC lot candidates and captured revisions.
- GET /v3/lot-state?id=<rowid>: identity, quantity, location, etag and
  footprint metadata etag. Refresh state before mutation.
- GET /v3/location-state?id=<location UID>: code/name/disabled and etag.
- POST /v3/mutate: write token required, JSON with UUID `request_id`,
  `action` and `params`. No arbitrary SQL/table/path operations.
  Retry a timed-out request with the SAME ID and body; use new ID only when
  changing intent. Reuse with different data or stale etag returns 409.

| Action | params |
|---|---|
| lot.location | rowid, etag, location_id (null clears; disabled target rejected) |
| lot.split | rowid, etag, new_qty (positive less than current qty) |
| location.create | code, name |
| location.update | id, etag, code, name, disabled (boolean) |
| footprint.alias | footprint (full KiCad ID), expected_alias (empty if no alias), alias |
| part.footprint | rowid, etag, footprint_etag, footprint (full ID or blank) |
| import.csv | file_name, supplier (LCSC or DK), content (base64 CSV up to 4 MiB) |

Responses include request ID and result. SQLite BEGIN IMMEDIATE and
idempotency record commit together; validation failure does not mutate.
401 unauthorized, 403 write token required, 405 unsupported method,
409 stale/conflict, 400 malformed/invalid, 503 database unavailable.

## Backup / restore

```sh
python3 app/inventory_server.py backup --data-dir data --output backup-new.db
```

SQLite online backup refuses overwrite, verifies integrity and prints SHA-256.
Store separate protected copies; test restoring by initializing a NEW test
installation. Never replace a live DB while a server is running.
Schedule automatic backups with retention/restore checks before cutover.

## Production cutover gates

1. Capture current workstation snapshots; reconcile import/lot quantities
   and conflicting locations. Confirm authoritative copy.
2. Verify new v3 client package on both real workstations; automated two-client
   mutation/CSV/QR tests pass, but acceptance on real installed plugin and network
   still required. No silent fallback.
3. Verify both installers including native service start/stop at boot and
   low-privilege ACLs; persistent client configuration outside PCM files (already implemented).
4. Approve VPN-restricted firewall and production inventory service, take consistent
   final snapshot, enable write access only for authorized clients, test
   restore and rollback. Verify every workstation uses same server.
5. Freeze old DBs (retain backups) only after the inventory owner approves.

References: [Microsoft sc.exe create](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/sc-create),
[WinGet install options](https://learn.microsoft.com/windows/package-manager/winget/install).

### Offline inventory cache revision endpoint (v1.1.8 test)

Authenticated GET /v3/snapshot returns the full inventory search projection,
aliases, an opaque content revision, and live mutation states only when the
request uses the write token. GET /v3/snapshot?revision=<revision> returns
only the revision and unchanged=true when the projection and authorized live
states still match. GET /v3/capabilities advertises snapshot_revision.
Read tokens cannot acquire write states. Changes remain atomic; no new DB
schema, permissions or write actions are introduced. Existing clients and
older deployed servers remain compatible. The client never caches write
states or tokens and never queues offline edits.
