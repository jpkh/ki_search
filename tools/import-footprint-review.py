#!/usr/bin/env python3
"""Import reviewed part metadata. Dry run by default; --apply requires backup."""
import argparse
import importlib.util
import pathlib
import sqlite3
from contextlib import closing
import json

root=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('part_metadata',root/'plugins'/'part_metadata.py')
metadata=importlib.util.module_from_spec(spec);spec.loader.exec_module(metadata)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',type=pathlib.Path,required=True)
    parser.add_argument('--review',type=pathlib.Path,required=True)
    parser.add_argument('--footprint-root',type=pathlib.Path,required=True)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--backup',type=pathlib.Path)
    args=parser.parse_args()
    if not args.db.is_file() or not args.review.is_file() or not args.footprint_root.is_dir():
        parser.error('Database, review and footprint directory must exist.')
    if args.apply and (not args.backup or args.backup.exists()
                       or args.backup.resolve()==args.db.resolve()):
        parser.error('--apply requires a new backup file path.')
    if not args.apply:
        with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro',uri=True)) as conn:
            print(json.dumps(metadata.import_review(conn,args.review,args.footprint_root)))
        return
    # Backup first; use a read transaction with reserved writer lock for the
    # subsequent migration. Never overwrite purchase or existing metadata rows.
    with closing(sqlite3.connect(args.db,timeout=5)) as conn:
        with closing(sqlite3.connect(args.backup)) as backup:
            conn.backup(backup)
            if backup.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise RuntimeError('Backup integrity check failed.')
            snapshot_digest=metadata.state_digest(backup,include_metadata=True)
        conn.execute('BEGIN IMMEDIATE')
        try:
            if metadata.state_digest(conn,include_metadata=True)!=snapshot_digest:
                raise RuntimeError('Inventory changed after backup. Retry when all writers are idle.')
            before=metadata.state_digest(conn)
            stats=metadata.import_review(conn,args.review,args.footprint_root,apply=True)
            if conn.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise RuntimeError('Database integrity check failed.')
            if metadata.state_digest(conn)!=before:
                raise RuntimeError('Purchase data changed unexpectedly.')
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        print(json.dumps(stats))
if __name__=='__main__':
    main()
