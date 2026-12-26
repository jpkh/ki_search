"""Part-level footprint mappings, independent of physical purchase lots.

A review-only candidate never becomes the assigned footprint. No existing
components, imports, locations or meta columns are changed.
Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import csv
import hashlib
import json
import pathlib
import re
import sqlite3
from datetime import datetime, timezone

SUPPLIER_SQL = """CASE UPPER(TRIM(COALESCE(c.supplier,i.supplier,'')))
    WHEN 'LC' THEN 'LCSC' WHEN 'DK' THEN 'DK'
    WHEN 'DIGIKEY' THEN 'DK' WHEN 'DIGI-KEY' THEN 'DK'
    ELSE UPPER(TRIM(COALESCE(c.supplier,i.supplier,''))) END"""

SCHEMA = """CREATE TABLE IF NOT EXISTS part_metadata (
    supplier TEXT NOT NULL COLLATE NOCASE,
    supplier_part_number TEXT NOT NULL COLLATE NOCASE,
    mpn TEXT NOT NULL COLLATE NOCASE,
    manufacturer TEXT NOT NULL COLLATE NOCASE,
    footprint TEXT NOT NULL DEFAULT '',
    footprint_status TEXT NOT NULL CHECK(footprint_status IN
        ('standard_package','manual_verified','review')),
    evidence TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (supplier,supplier_part_number,mpn,manufacturer)
)"""


def canonical_supplier(value):
    v=(value or '').strip().upper()
    return {'LC':'LCSC','DIGIKEY':'DK','DIGI-KEY':'DK'}.get(v,v)


def identity(supplier,pn,mpn,maker):
    return tuple([canonical_supplier(supplier)]+[
        str(x or '').strip() for x in (pn,mpn,maker)])


def key(values):
    return tuple(str(x or '').strip().casefold() for x in values)


def ensure_part_metadata(conn):
    conn.execute(SCHEMA)


def has_metadata(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='part_metadata'").fetchone())


def state_digest(conn, include_metadata=False):
    """Fingerprint purchase data and schema (not physical SQLite file layout)."""
    tables=['components','imports','locations','meta']
    if include_metadata:
        tables.append('part_metadata')
    h=hashlib.sha256()
    for table in tables:
        schema=conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone()
        h.update(json.dumps([table,schema],ensure_ascii=False).encode('utf-8'))
        if schema:
            for row in conn.execute('SELECT rowid,* FROM '+table+' ORDER BY rowid'):
                h.update(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode('utf-8'))
    return h.hexdigest()


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def validate_footprint(value):
    value=(value or '').strip()
    if not value:
        return ''
    if (len(value)>240 or value.count(':')!=1 or
            not re.fullmatch(r'[^:\/\\\x00-\x1f]+:[^:\/\\\x00-\x1f]+',value)
            or any(t in ('.','..') for t in value.split(':'))):
        raise ValueError('Enter an exact KiCad Library:Footprint ID (or leave blank).')
    return value


def _insert(conn, ident, fp, status, evidence, overwrite=False):
    if not all(ident):
        raise ValueError('The supplier, supplier PN, MPN and manufacturer must be known.')
    fp=validate_footprint(fp)
    sql="""INSERT INTO part_metadata
      (supplier,supplier_part_number,mpn,manufacturer,footprint,footprint_status,evidence,updated_at)
      VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(supplier,supplier_part_number,mpn,manufacturer) """
    sql+=("""DO UPDATE SET footprint=excluded.footprint,footprint_status=excluded.footprint_status,
          evidence=excluded.evidence,updated_at=excluded.updated_at"""
          if overwrite else 'DO NOTHING')
    return conn.execute(sql,ident+(fp,status,evidence,timestamp())).rowcount


def set_footprint(db_path,rowid,expected_identity,fp):
    """Explicit human assignment; stale lot identity cannot update another part."""
    fp=validate_footprint(fp)
    conn=sqlite3.connect(db_path,timeout=5)
    try:
        conn.execute('BEGIN IMMEDIATE')
        row=conn.execute('SELECT '+SUPPLIER_SQL+''',c.lcsc_part_number,
            c.manufacture_part_number,c.manufacturer
            FROM components c LEFT JOIN imports i ON i.rowid=c.import_id
            WHERE c.rowid=?''',(rowid,)).fetchone()
        if not row or key(identity(*row))!=key(expected_identity):
            raise ValueError('The selected lot changed. Search again.')
        ensure_part_metadata(conn)
        _insert(conn,identity(*row),fp,
                'manual_verified' if fp else 'review',
                'User verified assignment' if fp else 'User cleared assignment',
                overwrite=True)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _standard_ready(fp,pkg,descriptions,fp_root):
    types={'Resistor_SMD':('R',r'\bresistors?\b'),
           'Capacitor_SMD':('C',r'\b(?:MLCC|ceramic capacitors?)\b'),
           'Inductor_SMD':('L',r'\b(?:inductors?|ferrite beads?)\b')}
    sizes=dict(zip(('0201','0402','0603','0805','1206','1210','2010','2512'),
                   ('0603','1005','1608','2012','3216','3225','5025','6332')))
    if pkg not in sizes or ':' not in fp:
        return False
    lib,name=fp.split(':',1)
    if lib not in types:
        return False
    prefix,category=types[lib]
    if name!='{}_{}_{}Metric'.format(prefix,pkg,sizes[pkg]):
        return False
    if not (pathlib.Path(fp_root)/(lib+'.pretty')/(name+'.kicad_mod')).is_file():
        return False
    for desc in descriptions:
        if not re.search(r'(?<!\d)'+re.escape(pkg)+r'(?!\d)',desc):
            return False
        if not re.search(category,desc,re.I):
            return False
        if re.search(r'\b(?:array|network|thermistor|potentiometer|fuse)\b',desc,re.I):
            return False
    return True


def import_review(conn,csv_path,fp_root,*,apply=False):
    """Validate a private review export against current stock. Never overwrite.

    Caller owns transaction and backup; dry-run makes no schema or row edits.
    """
    all_rows=conn.execute('SELECT '+SUPPLIER_SQL+''',c.lcsc_part_number,
              c.manufacture_part_number,c.manufacturer,c.package,c.description
              FROM components c LEFT JOIN imports i ON i.rowid=c.import_id''').fetchall()
    groups={}
    for row in all_rows:
        ident=identity(*row[:4])
        groups.setdefault(key(ident[:2]),[]).append((ident,row[4] or '',row[5] or ''))
    existing={}
    if has_metadata(conn):
        for row in conn.execute('SELECT supplier,supplier_part_number,mpn,manufacturer,footprint_status FROM part_metadata'):
            existing[key(row[:4])]=row[4]
    planned=[]
    stats=dict(standard=0,review=0,skipped_existing=0,skipped_mismatch=0)
    with pathlib.Path(csv_path).open(encoding='utf-8-sig',newline='') as f:
        seen=set()
        for row in csv.DictReader(f):
            lookup=key(identity(row['Supplier'],row['Supplier PN'],'','')[:2])
            if lookup in seen:
                raise ValueError('Duplicate supplier part in review CSV.')
            seen.add(lookup)
            lots=groups.get(lookup,[])
            if not lots or len({key(r[0]) for r in lots})!=1 or len({r[1].strip() for r in lots})!=1:
                stats['skipped_mismatch']+=1
                continue
            ident,pkg,_=lots[0];pkg=pkg.strip()
            if (not all(ident) or key(ident[2:])!=key((row['MPN'],row['Manufacturer']))
                    or pkg!=row['Package'].strip()
                    or len(lots)!=int(row['Lot rows'])):
                stats['skipped_mismatch']+=1
                continue
            if key(ident) in existing:
                stats['skipped_existing']+=1
                continue
            fp=validate_footprint(row.get('Proposed KiCad footprint',''))
            status='review'
            if (row['Review status']=='STANDARD_PACKAGE_READY'
                    and _standard_ready(fp,pkg,[r[2] for r in lots],fp_root)):
                status='standard_package'
            stats['standard' if status=='standard_package' else 'review']+=1
            planned.append((ident,fp,status,row.get('Evidence','')[:1000]))
    if apply:
        ensure_part_metadata(conn)
        for args in planned:
            if _insert(conn,*args)!=1:
                raise RuntimeError('Part metadata changed; retry from a new preview.')
    return stats
