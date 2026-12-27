"""Exact, user-editable footprint display names; no CAD identity changes."""
import pathlib
import sqlite3
from contextlib import closing
from .part_metadata import validate_footprint

SIZES = {'0201':'0603', '0402':'1005', '0603':'1608', '0805':'2012',
         '1206':'3216', '1210':'3225', '2010':'5025', '2512':'6332'}
DEFAULT_ALIASES = {
    '{}:{}_{}_{}Metric'.format(lib, prefix, size, metric): '{}_{}'.format(prefix,size)
    for lib,prefix in [('Resistor_SMD','R'),('Capacitor_SMD','C'),('Inductor_SMD','L')]
    for size,metric in SIZES.items()
}


def has_aliases(conn):
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='footprint_aliases'").fetchone())


def ensure_aliases(conn):
    if has_aliases(conn):
        return
    conn.execute("CREATE TABLE IF NOT EXISTS footprint_aliases "
                 "(footprint TEXT PRIMARY KEY NOT NULL, alias TEXT NOT NULL DEFAULT '')")
    conn.executemany("INSERT OR IGNORE INTO footprint_aliases(footprint,alias) VALUES (?,?)",
                     DEFAULT_ALIASES.items())


def aliases_in(conn):
    if not has_aliases(conn):
        return {}
    return dict(conn.execute("SELECT footprint,alias FROM footprint_aliases WHERE alias <> ''"))


def read_aliases(path):
    with closing(sqlite3.connect(pathlib.Path(path).resolve().as_uri()+'?mode=ro',
                                 uri=True,timeout=3)) as conn:
        return aliases_in(conn)


def set_alias(path, footprint, alias):
    footprint=validate_footprint(footprint)
    alias=alias.strip()
    if not footprint or len(alias)>64 or any(ord(c)<32 or ord(c)==127 for c in alias):
        raise ValueError('Enter an exact footprint ID and up to 64 printable characters.')
    if not pathlib.Path(path).is_file():
        raise ValueError('Database not found.')
    with closing(sqlite3.connect(path,timeout=3)) as conn:
        conn.execute('BEGIN IMMEDIATE')
        ensure_aliases(conn)
        # Blank is an explicit choice to show the full CAD ID, including defaults.
        conn.execute("INSERT INTO footprint_aliases (footprint,alias) VALUES (?,?) "
                     "ON CONFLICT(footprint) DO UPDATE SET alias=excluded.alias",(footprint,alias))
        conn.commit()


def display_footprint_id(footprint, aliases):
    value=footprint or ''
    return aliases.get(value) or value
