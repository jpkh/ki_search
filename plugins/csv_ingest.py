"""Shared LCSC/DigiKey CSV ingestion; caller owns the database transaction."""
import csv,hashlib,io,re,math
from datetime import datetime
from .config import SCHEMA_VERSION
from .package_codes import normalize_lcsc_package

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


def _parse_float(val, default=0.0):
    try:
        if val is None:
            return default
        s = str(val).strip().replace('€', '').replace('$', '').replace(',', '.')
        if s == '' or s == '-':
            return default
        n=float(s)
        return n if math.isfinite(n) else default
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


def ingest(conn,file_name,raw,supplier):
    if supplier not in ('LCSC','DK'): raise ValueError('Supplier import not implemented.')
    if not isinstance(file_name,str) or not file_name.lower().endswith('.csv') or not (1<=len(file_name)<=255) or any(c in file_name for c in ('/',chr(92),':')) or any(ord(c)<32 for c in file_name):
        raise ValueError('Invalid CSV filename.')
    decoded=raw.decode('utf-8-sig')
    content_hash=hashlib.sha256(raw).hexdigest()
    okey=order_key(file_name)
    added = 0
    skipped = 0
    skipped_subtotal = 0
    skipped_no_qty = 0
    skipped_no_pn = 0
    no_price = 0
    rows_read = 0
    cur=conn.cursor()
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
    currency = 'EUR' if '\u20ac' in decoded.partition('\n')[0] else 'USD'

    # Register the import first to get its unique import number
    cur.execute(
        "INSERT INTO imports (file_name, content_hash, supplier, imported_at, rows_added, currency, order_key) "
        "VALUES (?, ?, ?, ?, 0, ?, ?)",
        (file_name, content_hash, supplier, now, currency, okey))
    import_id = cur.lastrowid

    with io.StringIO(decoded,newline='') as f:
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
            if qty is None or qty == 0 or qty > 9223372036854775807:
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

