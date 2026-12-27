##########################################################
#
# Script: importer.py
# Author: Jani Hirvinen (jpkh)
# Contact: jphelirc@gmail.com
# Repository: https://github.com/jpkh/ki_search
#
# Copyright (c) 2026 Jani Hirvinen
# License: GPL-3.0 - see the LICENSE file
#
# Description: CSV import, database schema, stats and import dialog.
#
##########################################################

import csv
import hashlib
import os
import re
import sqlite3
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

import wx

from .config import LOCATIONS, SCHEMA_VERSION
from .package_codes import normalize_lcsc_package
from .part_metadata import ensure_part_metadata
from .footprint_aliases import ensure_aliases


LOCATION_ID_START = 1001


def _migrate_locations(conn):
    """Create/upgrade the locations table and seed it.

    Locations reference components by a stable serial id starting at
    LOCATION_ID_START (R01 -> 1001). The component rows' legacy `location`
    text is left untouched; `location_id` becomes the source of truth.
    """
    cur = conn.cursor()

    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='locations'")
    exists = cur.fetchone() is not None
    old_codes = []
    if exists:
        cur.execute("PRAGMA table_info(locations)")
        cols = [r[1] for r in cur.fetchall()]
        if 'code' not in cols or 'name' not in cols or 'disabled' not in cols:
            # Old schema (single-column name list): keep the codes, rebuild
            for col in ('name', 'code'):
                if col in cols:
                    old_codes = [r[0] for r in
                                 cur.execute("SELECT {} FROM locations".format(col)).fetchall()]
                    break
            cur.execute("DROP TABLE locations")

    cur.execute('''
    CREATE TABLE IF NOT EXISTS locations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        code TEXT UNIQUE NOT NULL,
        name TEXT DEFAULT '',
        disabled INTEGER DEFAULT 0
    )
    ''')

    # Canonical order first (R01 -> 1001 ...), then legacy codes found on
    # component rows, deduplicated.
    codes = []
    seen = set()
    for c in LOCATIONS:
        if c not in seen:
            seen.add(c)
            codes.append(c)
    for c in old_codes:
        if c not in seen:
            seen.add(c)
            codes.append(c)
    for (c,) in cur.execute(
            "SELECT DISTINCT location FROM components "
            "WHERE location IS NOT NULL AND location != ''"):
        if c not in seen:
            seen.add(c)
            codes.append(c)

    existing_ids = {r[0] for r in cur.execute("SELECT id FROM locations")}
    existing_codes = {r[0] for r in cur.execute("SELECT code FROM locations")}
    next_id = LOCATION_ID_START
    for c in codes:
        if c in existing_codes:
            continue
        while next_id in existing_ids:
            next_id += 1
        cur.execute("INSERT INTO locations (id, code) VALUES (?, ?)", (next_id, c))
        existing_ids.add(next_id)
        next_id += 1

    # Migrate the legacy text codes on component rows to ids (idempotent).
    cur.execute('''
    UPDATE components
       SET location_id = (SELECT l.id FROM locations l WHERE l.code = components.location)
     WHERE location_id IS NULL
       AND location IS NOT NULL AND location != ''
    ''')


def ensure_schema(db_path):
    """Create the components and meta tables if missing."""
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute('''
    CREATE TABLE IF NOT EXISTS components (
        lcsc_part_number TEXT,
        manufacture_part_number TEXT,
        manufacturer TEXT,
        customer_no TEXT,
        package TEXT,
        description TEXT,
        rohs TEXT,
        order_qty INTEGER,
        min_mult_order_qty TEXT,
        unit_price REAL,
        order_price REAL,
        supplier TEXT DEFAULT 'LC',
        import_id INTEGER,
        schema_version INTEGER DEFAULT 1,
        location TEXT
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS meta (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    ''')
    cur.execute('''
    CREATE TABLE IF NOT EXISTS imports (
        file_name TEXT PRIMARY KEY,
        content_hash TEXT,
        supplier TEXT,
        imported_at TEXT,
        rows_added INTEGER,
        currency TEXT,
        order_key TEXT
    )
    ''')

    # Migrations for older databases
    cur.execute("PRAGMA table_info(components)")
    columns = [row[1] for row in cur.fetchall()]
    if 'import_id' not in columns:
        cur.execute("ALTER TABLE components ADD COLUMN import_id INTEGER")
    if 'schema_version' not in columns:
        cur.execute("ALTER TABLE components ADD COLUMN schema_version INTEGER")
        # Stamp pre-versioning rows so they are distinguishable from new imports
        cur.execute("UPDATE components SET schema_version = 0 WHERE schema_version IS NULL")
    if 'location' not in columns:
        cur.execute("ALTER TABLE components ADD COLUMN location TEXT")
    if 'location_id' not in columns:
        cur.execute("ALTER TABLE components ADD COLUMN location_id INTEGER")

    cur.execute("PRAGMA table_info(imports)")
    import_columns = [row[1] for row in cur.fetchall()]
    if 'currency' not in import_columns:
        cur.execute("ALTER TABLE imports ADD COLUMN currency TEXT")
    if 'order_key' not in import_columns:
        cur.execute("ALTER TABLE imports ADD COLUMN order_key TEXT")
        # Backfill order keys from the file names of previous imports
        for row in cur.execute("SELECT rowid, file_name FROM imports").fetchall():
            key = order_key(row[1])
            if key:
                cur.execute(
                    "UPDATE imports SET order_key = ? WHERE rowid = ?",
                    (key, row[0]))

    _migrate_locations(conn)
    ensure_part_metadata(conn)
    ensure_aliases(conn)

    cur.execute(
        "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),))

    conn.commit()
    conn.close()


def set_component_location(db_path, rowid, location_id):
    """Update the stored location (by locations.id) for a component row.

    Also clears the legacy `location` text so the display cannot fall back
    to a stale code after a "clear" or a change.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE components SET location_id = ?, location = NULL WHERE rowid = ?",
            (location_id or None, rowid))
        conn.commit()
    finally:
        conn.close()


def split_component_lot(db_path, rowid, new_qty, expected_qty,
                        expected_part, expected_import_id):
    """Split one physical lot, keeping the original location on the remainder.

    The new lot starts unassigned. Both keep supplier/order provenance and
    unit price; the extended price is allocated proportionally, not copied.
    A write transaction and stale-row check prevent concurrent double splits.
    No schema changes and no changes to the historical imports row.
    """
    if type(new_qty) is not int or new_qty <= 0:
        raise ValueError("New lot quantity must be a positive whole number.")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT order_qty, order_price, lcsc_part_number, import_id "
            "FROM components WHERE rowid = ?", (rowid,)).fetchone()
        if row is None:
            raise ValueError("This component lot no longer exists. Search again.")
        qty, total, part, import_id = row
        if (qty != expected_qty or part != expected_part
                or import_id != expected_import_id):
            raise ValueError("This lot changed since the search. Search again.")
        if type(qty) is not int or not 0 < new_qty < qty:
            raise ValueError("New lot quantity must be less than the current lot.")
        remaining_qty = qty - new_qty
        if total is None:
            new_total = remaining_total = None
        else:
            amount = Decimal(str(total))
            exact = amount * Decimal(new_qty) / Decimal(qty)
            # Retain the original total's precision, at least four decimals.
            # Do not round a nonzero allocation down to zero (the price
            # repair tool treats zero as a missing price).
            quantum = Decimal(1).scaleb(min(-4, amount.as_tuple().exponent))
            allocated = exact.quantize(quantum, rounding=ROUND_HALF_UP)
            if amount and (not allocated or allocated == amount):
                allocated = exact
            new_total = float(allocated)
            remaining_total = float(amount - allocated)

        created = conn.execute("""
            INSERT INTO components (
                lcsc_part_number, manufacture_part_number, manufacturer,
                customer_no, package, description, rohs, order_qty,
                min_mult_order_qty, unit_price, order_price, supplier,
                import_id, schema_version, location, location_id
            )
            SELECT lcsc_part_number, manufacture_part_number, manufacturer,
                   customer_no, package, description, rohs, ?,
                   min_mult_order_qty, unit_price, ?, supplier,
                   import_id, schema_version, NULL, NULL
            FROM components WHERE rowid = ?
            """, (new_qty, new_total, rowid))
        if created.rowcount != 1:
            raise RuntimeError("Could not create the new lot.")
        new_rowid = created.lastrowid
        changed = conn.execute(
            "UPDATE components SET order_qty = ?, order_price = ? WHERE rowid = ?",
            (remaining_qty, remaining_total, rowid))
        if changed.rowcount != 1:
            raise RuntimeError("Could not update the original lot.")
        conn.commit()
        return new_rowid
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_locations(db_path, include_disabled=False):
    """Return [(id, code, name, disabled), ...], active first, then disabled."""
    ensure_schema(db_path)
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT id, code, name, disabled FROM locations ORDER BY disabled, id").fetchall()
    finally:
        conn.close()
    return [(r[0], r[1], r[2] or '', r[3]) for r in rows
            if include_disabled or not r[3]]


def add_location(db_path, code, name=''):
    """Add a new storage location. Raises ValueError on bad input."""
    code = (code or '').strip()
    if not code:
        raise ValueError("Location code cannot be empty.")
    name = (name or '').strip()
    ensure_schema(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "INSERT INTO locations (code, name) VALUES (?, ?)", (code, name))
        conn.commit()
    except sqlite3.IntegrityError:
        raise ValueError("Location '{}' already exists.".format(code))
    finally:
        conn.close()


def update_location(db_path, location_id, code, name=''):
    """Update a location's code and name. Raises ValueError on bad input."""
    code = (code or '').strip()
    if not code:
        raise ValueError("Location code cannot be empty.")
    name = (name or '').strip()
    ensure_schema(db_path)
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM locations WHERE code = ? AND id != ?",
                    (code, location_id))
        if cur.fetchone()[0]:
            raise ValueError("Location '{}' already exists.".format(code))
        cur.execute(
            "UPDATE locations SET code = ?, name = ? WHERE id = ?",
            (code, name, location_id))
        conn.commit()
    finally:
        conn.close()


def set_location_disabled(db_path, location_id, disabled):
    """Enable (0) or disable (1) a storage location."""
    ensure_schema(db_path)
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE locations SET disabled = ? WHERE id = ?",
            (1 if disabled else 0, location_id))
        conn.commit()
    finally:
        conn.close()


def get_db_stats(db_path):
    """Return {'exists', 'total', 'last_update'} for the info line."""
    if not os.path.isfile(db_path):
        return {'exists': False, 'total': 0, 'last_update': None}

    try:
        conn = sqlite3.connect(db_path)
    except Exception:
        return {'exists': False, 'total': 0, 'last_update': None}
    cur = conn.cursor()
    total = 0
    last_update = None
    try:
        cur.execute('SELECT COUNT(*) FROM components')
        total = cur.fetchone()[0]
    except sqlite3.OperationalError:
        pass
    try:
        cur.execute("SELECT value FROM meta WHERE key = 'last_update'")
        row = cur.fetchone()
        if row:
            last_update = row[0]
    except sqlite3.OperationalError:
        pass
    conn.close()
    return {'exists': True, 'total': total, 'last_update': last_update}


def _file_hash(path):
    hasher = hashlib.sha256()
    with open(path, 'rb') as f:
        hasher.update(f.read())
    return hasher.hexdigest()


_LCSC_ORDER_RE = re.compile(r'WM(\d+)')
_DK_ORDER_RE = re.compile(r'DK_PRODUCTS_(\d+)')


def order_key(file_name):
    """Extract a supplier order number from a CSV file name.

    The LCSC export suffix is the export timestamp (re-exporting the same
    order changes it), so the order number is the stable duplicate key.
    Returns e.g. 'LCSC-2609210245', 'DK-84721215' or None.
    """
    m = _LCSC_ORDER_RE.search(file_name or '')
    if m:
        return 'LCSC-' + m.group(1)
    m = _DK_ORDER_RE.search(file_name or '')
    if m:
        return 'DK-' + m.group(1)
    return None


def _is_duplicate(csv_path, cvsdone_folder):
    """True if an identical file was already imported (content hash)."""
    if not os.path.isdir(cvsdone_folder):
        return False
    new_hash = _file_hash(csv_path)
    for name in os.listdir(cvsdone_folder):
        try:
            if new_hash == _file_hash(os.path.join(cvsdone_folder, name)):
                return True
        except Exception:
            continue
    return False


def _parse_float(val, default=0.0):
    try:
        if val is None:
            return default
        s = str(val).strip().replace('€', '').replace('$', '').replace(',', '.')
        if s == '' or s == '-':
            return default
        return float(s)
    except Exception:
        return default


def _parse_qty(val):
    try:
        s = str(val).strip()
        return int(s) if s.isdigit() else None
    except Exception:
        return None


UNIT_PRICE_KEYS = ('Unit Price($)', 'Unit Price(€)', 'Unit Price')
ORDER_PRICE_KEYS = ('Order Price($)', 'Order Price(€)',
                    'Ext.Price($)', 'Ext.Price(€)', 'Extended Price')


def _get_unit(row):
    for key in UNIT_PRICE_KEYS:
        if row.get(key):
            return _parse_float(row[key])
    return 0.0


def _get_order(row):
    for key in ORDER_PRICE_KEYS:
        if row.get(key):
            return _parse_float(row[key])
    return 0.0


def _header_has_euro(csv_path):
    with open(csv_path, 'r', encoding='utf-8-sig', errors='replace') as f:
        header = f.readline()
    return '€' in header


def import_csv(db_path, csv_path, supplier):
    """Import a supplier CSV into the database.

    Returns a dict: file_name, rows_read, added, skipped, skipped_subtotal,
    skipped_no_qty, no_price, currency. Moves the processed file into
    cvsdone/ next to the database. Raises on error (message shown by the
    caller).
    """
    if supplier not in ('LCSC', 'DK'):
        raise ValueError("{} import is not implemented yet.".format(supplier))

    ensure_schema(db_path)
    db_dir = os.path.dirname(os.path.abspath(db_path))
    cvsdone = os.path.join(db_dir, 'cvsdone')

    file_name = os.path.basename(csv_path)
    content_hash = _file_hash(csv_path)
    okey = order_key(file_name)

    # Legacy fallback: identical file already archived in cvsdone/
    if _is_duplicate(csv_path, cvsdone):
        raise RuntimeError(
            "This CSV was already imported (identical file found in cvsdone/).")

    added = 0
    skipped = 0
    skipped_subtotal = 0
    skipped_no_qty = 0
    skipped_no_pn = 0
    no_price = 0
    rows_read = 0
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    try:
        # Duplicate check against the import log: content hash, file name,
        # or (for LCSC/DigiKey exports) the same supplier order number.
        cur.execute(
            "SELECT file_name, imported_at, order_key FROM imports "
            "WHERE content_hash = ? OR file_name = ?",
            (content_hash, file_name))
        existing = cur.fetchone()
        if existing:
            raise RuntimeError(
                "This CSV was already imported as '{}' on {}.".format(
                    existing[0], existing[1]))
        if okey:
            cur.execute(
                "SELECT file_name, imported_at FROM imports WHERE order_key = ?",
                (okey,))
            existing = cur.fetchone()
            if existing:
                raise RuntimeError(
                    "This CSV is another export of the same supplier order "
                    "(already imported as '{}' on {}).".format(
                        existing[0], existing[1]))

        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        currency = 'EUR' if _header_has_euro(csv_path) else 'USD'

        # Register the import first to get its unique import number
        cur.execute(
            "INSERT INTO imports (file_name, content_hash, supplier, imported_at, rows_added, currency, order_key) "
            "VALUES (?, ?, ?, ?, 0, ?, ?)",
            (file_name, content_hash, supplier, now, currency, okey))
        import_id = cur.lastrowid

        with open(csv_path, newline='', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            for row in reader:
                rows_read += 1
                # EUR detection: a € sign in a price field -> EUR, else USD
                if currency == 'USD':
                    for key in UNIT_PRICE_KEYS + ORDER_PRICE_KEYS:
                        v = row.get(key)
                        if v is not None and '€' in str(v):
                            currency = 'EUR'
                            break
                if any('subtotal' in (str(v or '').lower()) for v in row.values()):
                    skipped += 1
                    skipped_subtotal += 1
                    continue

                qty = _parse_qty(row.get('Quantity') or row.get('Order Qty.')
                                 or row.get('Qty') or row.get('Qty.'))
                if qty is None or qty == 0:
                    skipped += 1
                    skipped_no_qty += 1
                    continue

                if supplier == 'LCSC':
                    if not (row.get('LCSC Part Number') or '').strip():
                        skipped += 1
                        skipped_no_pn += 1
                        continue
                    min_mult_raw = (
                        row.get('Min/Mult Order Qty.') or
                        row.get('Min\\Mult Order Qty.') or
                        row.get('Min Mult Order Qty.') or
                        row.get('Min/Mult Qty') or
                        row.get('Min Mult Qty') or '')
                    data = {
                        'lcsc_part_number': (row.get('LCSC Part Number') or '').strip(),
                        'manufacture_part_number': (row.get('Manufacture Part Number') or '').strip(),
                        'manufacturer': (row.get('Manufacturer') or '').strip(),
                        'customer_no': (row.get('Customer NO.') or '').strip(),
                        'package': normalize_lcsc_package(row.get('Package')),
                        'description': (row.get('Description') or '').strip(),
                        'rohs': (row.get('RoHS') or '').strip(),
                        'order_qty': qty,
                        'min_mult_order_qty': min_mult_raw.strip(),
                        'unit_price': _get_unit(row),
                        'order_price': _get_order(row),
                        'supplier': 'LCSC',
                    }
                else:  # DK (DigiKey)
                    if not (row.get('DigiKey Part #') or '').strip():
                        skipped += 1
                        skipped_no_pn += 1
                        continue
                    data = {
                        'lcsc_part_number': (row.get('DigiKey Part #') or '').strip(),
                        'manufacture_part_number': (row.get('Manufacturer Part Number') or '').strip(),
                        'manufacturer': (row.get('Manufacturer') or '').strip(),
                        'customer_no': '',
                        'package': '',
                        'description': (row.get('Description') or '').strip(),
                        'rohs': '',
                        'order_qty': qty,
                        'min_mult_order_qty': '',
                        'unit_price': _get_unit(row),
                        'order_price': _get_order(row),
                        'supplier': 'DK',
                    }

                data['import_id'] = import_id
                data['schema_version'] = SCHEMA_VERSION
                if data['unit_price'] == 0:
                    no_price += 1
                cur.execute('''
                    INSERT INTO components (
                        lcsc_part_number, manufacture_part_number, manufacturer,
                        customer_no, package, description, rohs,
                        order_qty, min_mult_order_qty, unit_price, order_price, supplier, import_id, schema_version
                    ) VALUES (
                        :lcsc_part_number, :manufacture_part_number, :manufacturer,
                        :customer_no, :package, :description, :rohs,
                        :order_qty, :min_mult_order_qty, :unit_price, :order_price, :supplier, :import_id, :schema_version
                    )
                ''', data)
                added += 1

        cur.execute(
            "UPDATE imports SET rows_added = ?, imported_at = ?, currency = ? WHERE rowid = ?",
            (added, now, currency, import_id))
        cur.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('last_update', ?)",
            (now,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    # Move the processed file into cvsdone/ (unique name)
    os.makedirs(cvsdone, exist_ok=True)
    target = os.path.join(cvsdone, os.path.basename(csv_path))
    base, ext = os.path.splitext(target)
    n = 1
    while os.path.exists(target):
        target = "{}_{}{}".format(base, n, ext)
        n += 1
    os.rename(csv_path, target)

    return {
        'file_name': file_name,
        'rows_read': rows_read,
        'added': added,
        'skipped': skipped,
        'skipped_subtotal': skipped_subtotal,
        'skipped_no_qty': skipped_no_qty,
        'skipped_no_pn': skipped_no_pn,
        'no_price': no_price,
        'currency': currency,
    }


MAX_IMPORT_FILES = 5

SUPPLIER_LABELS = {'LCSC': 'LCSC', 'DK': 'DigiKey', 'M': 'Mouser'}


def detect_supplier(csv_path):
    """Guess the supplier from the CSV header, falling back to the file name.

    Returns 'LCSC', 'DK', 'M' or None when unknown.
    """
    try:
        with open(csv_path, 'r', encoding='utf-8-sig', errors='replace') as f:
            header = f.readline().lower()
    except Exception:
        header = ''
    if 'digikey part' in header:
        return 'DK'
    if 'mouser part' in header:
        return 'M'
    if 'lcsc part number' in header:
        return 'LCSC'

    name = os.path.basename(csv_path).lower()
    if name.startswith('lcsc'):
        return 'LCSC'
    if name.startswith('dk_') or name.startswith('digikey'):
        return 'DK'
    if 'mouser' in name:
        return 'M'
    return None


class ImportResultsDialog(wx.Dialog):
    """Scrollable summary of a multi-file import run."""

    def __init__(self, parent, lines):
        super().__init__(parent, title="Import Results", size=(560, 420))
        vbox = wx.BoxSizer(wx.VERTICAL)
        self.text = wx.TextCtrl(self,
                                style=wx.TE_MULTILINE | wx.TE_READONLY | wx.HSCROLL)
        self.text.SetValue("\n".join(lines))
        vbox.Add(self.text, proportion=1, flag=wx.EXPAND | wx.ALL, border=10)
        close_btn = wx.Button(self, label="Close")
        vbox.Add(close_btn, flag=wx.ALIGN_RIGHT | wx.ALL, border=10)
        self.SetSizer(vbox)
        close_btn.Bind(wx.EVT_BUTTON, lambda e: self.EndModal(wx.ID_OK))
        self.Bind(wx.EVT_CLOSE, lambda e: self.EndModal(wx.ID_CANCEL))
        self.Centre(wx.BOTH)


class ImportDialog(wx.Dialog):
    SUPPLIERS = [('LCSC', 'LCSC'), ('DigiKey', 'DK'), ('Mouser', 'M')]

    def __init__(self, parent, db_path):
        super().__init__(parent, title="Import Components CSV", size=(520, 400))
        self.db_path = db_path
        self.files = []

        vbox = wx.BoxSizer(wx.VERTICAL)

        vbox.Add(wx.StaticText(self, label="Supplier format fallback (auto-detected per file when possible):"),
                 flag=wx.ALL, border=10)
        self.supplier_radio = wx.RadioBox(
            self, choices=[s[0] for s in self.SUPPLIERS],
            majorDimension=1, style=wx.RA_SPECIFY_ROWS)
        self.supplier_radio.SetSelection(0)  # LCSC is the default
        vbox.Add(self.supplier_radio, flag=wx.LEFT | wx.RIGHT, border=10)

        hbox = wx.BoxSizer(wx.HORIZONTAL)
        hbox.Add(wx.StaticText(self, label="CSV files (max {}):".format(MAX_IMPORT_FILES)),
                 flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        self.browse_btn = wx.Button(self, label="Browse…")
        hbox.Add(self.browse_btn,
                 flag=wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, border=5)
        self.count_label = wx.StaticText(self, label="0 selected")
        hbox.Add(self.count_label, flag=wx.ALIGN_CENTER_VERTICAL)
        vbox.Add(hbox, flag=wx.EXPAND | wx.LEFT | wx.RIGHT | wx.TOP, border=10)

        self.file_list = wx.ListBox(self, size=(-1, 100))
        vbox.Add(self.file_list, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=10)

        self.status = wx.StaticText(self, label="Target DB: {}".format(db_path))
        vbox.Add(self.status, flag=wx.LEFT | wx.RIGHT | wx.TOP, border=10)

        btns = self.CreateStdDialogButtonSizer(wx.OK | wx.CANCEL)
        vbox.Add(btns, flag=wx.ALIGN_RIGHT | wx.ALL, border=10)

        self.SetSizer(vbox)
        self.Fit()
        self.SetMinSize(self.GetSize())
        self.Centre(wx.BOTH)

        self.browse_btn.Bind(wx.EVT_BUTTON, self.on_browse)
        # Run the import on OK, however the button is reached
        ok_btn = self.FindWindowById(wx.ID_OK)
        if ok_btn:
            ok_btn.Bind(wx.EVT_BUTTON, self.on_import)
        self.Bind(wx.EVT_BUTTON, self.on_import, id=wx.ID_OK)
        self.Bind(wx.EVT_BUTTON, lambda e: self.EndModal(wx.ID_CANCEL),
                  id=wx.ID_CANCEL)

    def _refresh_file_list(self):
        self.file_list.Set([os.path.basename(p) for p in self.files])
        self.count_label.SetLabel("{} selected".format(len(self.files)))

    def on_browse(self, event):
        dlg = wx.FileDialog(
            self,
            message="Choose CSV files (max {})".format(MAX_IMPORT_FILES),
            defaultDir="",
            defaultFile="",
            wildcard="CSV files (*.csv)|*.csv",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST | wx.FD_MULTIPLE)
        if dlg.ShowModal() == wx.ID_OK:
            paths = list(dlg.GetPaths())
            if len(paths) > MAX_IMPORT_FILES:
                wx.MessageBox(
                    "Maximum {} files per import; only the first {} are kept.".format(
                        MAX_IMPORT_FILES, MAX_IMPORT_FILES),
                    "Warning", wx.OK | wx.ICON_WARNING)
                paths = paths[:MAX_IMPORT_FILES]
            self.files = paths
            self._refresh_file_list()
        dlg.Destroy()

    def on_import(self, event):
        if not self.files:
            wx.MessageBox("Please choose CSV files.", "Warning", wx.OK | wx.ICON_WARNING)
            return

        selected = self.SUPPLIERS[self.supplier_radio.GetSelection()][1]
        results = []
        for path in self.files:
            entry = {
                'name': os.path.basename(path),
                'selected': selected,
                'detected': detect_supplier(path),
                'res': None,
                'err': None,
            }
            entry['used'] = entry['detected'] or selected
            try:
                entry['res'] = import_csv(self.db_path, path, entry['used'])
            except Exception as e:
                entry['err'] = str(e)
            results.append(entry)

        lines = []
        total_added = 0
        total_skipped = 0
        errors = 0
        ok_count = 0
        for e in results:
            if e['err']:
                errors += 1
                lines.append("{}: ERROR — {}".format(e['name'], e['err']))
            else:
                ok_count += 1
                res = e['res']
                total_added += res['added']
                total_skipped += res['skipped']
                used_label = SUPPLIER_LABELS.get(e['used'], e['used'])
                if e['detected'] is None:
                    note = " — supplier not detected, imported as {}".format(used_label)
                elif e['detected'] != e['selected']:
                    note = " — auto-detected {}, selected was {}".format(
                        used_label, SUPPLIER_LABELS.get(e['selected'], e['selected']))
                else:
                    note = " — {}".format(used_label)
                lines.append("{}: OK{}".format(e['name'], note))
                lines.append("    Lines processed: {}, added: {}, skipped: {}, currency: {}".format(
                    res['rows_read'], res['added'], res['skipped'], res['currency']))
                if res['no_price']:
                    lines.append("    Warning: {} row(s) without price".format(res['no_price']))
                if res['skipped_subtotal']:
                    lines.append("    Warning: {} subtotal row(s) skipped".format(res['skipped_subtotal']))
                if res['skipped_no_qty']:
                    lines.append("    Warning: {} row(s) without quantity skipped".format(res['skipped_no_qty']))
                if res['skipped_no_pn']:
                    lines.append("    Warning: {} row(s) without supplier part number skipped".format(
                        res['skipped_no_pn']))
            lines.append("")

        lines.append("Total: {} file(s) OK, {} error(s); rows added: {}, rows skipped: {}".format(
            ok_count, errors, total_added, total_skipped))
        dlg = ImportResultsDialog(self, lines)
        dlg.ShowModal()
        dlg.Destroy()

        if ok_count:
            self.EndModal(wx.ID_OK)
        else:
            self.EndModal(wx.ID_CANCEL)
