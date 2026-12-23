"""Headless regression tests for CSV package import (no real database)."""

import csv
from contextlib import closing
import importlib
import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = '_ki_search_import_test'
plugin = types.ModuleType(PACKAGE)
plugin.__path__ = [str(ROOT / 'plugins')]
# Import the actual importer without KiCad/wx UI registration.
wx = types.ModuleType('wx')
wx.Dialog = object
with patch.dict(sys.modules, {PACKAGE: plugin, 'wx': wx}):
    importer = importlib.import_module(PACKAGE + '.importer')

spec = importlib.util.spec_from_file_location('bulk_import_test',
                                             ROOT / 'tools' / 'processcvs-new.py')
bulk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bulk)

CASES = (
    ('201', '0201'), ('402', '0402'), ('603', '0603'), ('805', '0805'),
    ('402.0', '0402'), (' 603 ', '0603'), ('0402', '0402'),
    ('01005', '01005'), ('1005', '1005'), ('1206', '1206'),
    ('2512', '2512'), ('123', '123'), ('123.0', '123.0'),
    ('SOT-23-5', 'SOT-23-5'), ('SMD,5.2x5.4mm', 'SMD,5.2x5.4mm'),
    ('', ''),
)


class PackageImportTest(unittest.TestCase):
    def test_normalize(self):
        for raw, expected in CASES:
            with self.subTest(raw=raw):
                self.assertEqual(importer.normalize_lcsc_package(raw), expected)
        self.assertEqual(importer.normalize_lcsc_package(None), '')

    def test_both_import_entry_points(self):
        for module in (importer, bulk):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp:
                folder = pathlib.Path(tmp)
                db = folder / 'components.db'
                source = folder / 'LCSC__WM9999999999_test.csv'
                headers = ('LCSC Part Number', 'Manufacture Part Number',
                           'Package', 'Description', 'Quantity',
                           'Unit Price($)', 'Ext.Price($)')
                with source.open('w', encoding='utf-8-sig', newline='') as f:
                    writer = csv.writer(f)
                    writer.writerow(headers)
                    for i, (raw, _) in enumerate(CASES):
                        writer.writerow(('C_TEST_' + str(i), 'MPN-' + str(i),
                                         raw, 'Test description', 2, '0.5', '1'))
                module.import_csv(str(db), str(source), 'LCSC')
                with closing(sqlite3.connect(str(db))) as conn:
                    rows = conn.execute('SELECT package, order_qty, unit_price '
                                        'FROM components ORDER BY rowid').fetchall()
                    self.assertEqual(rows, [(expected, 2, 0.5) for _, expected in CASES])
                self.assertTrue((folder / 'cvsdone' / source.name).is_file())
                # Re-exported order must remain blocked (different file and hash).
                duplicate = folder / 'LCSC__WM9999999999_second.csv'
                duplicate.write_text('LCSC Part Number,Package,Quantity\nTEST,402,1\n',
                                     encoding='utf-8')
                with self.assertRaises(RuntimeError):
                    module.import_csv(str(db), str(duplicate), 'LCSC')
                with closing(sqlite3.connect(str(db))) as conn:
                    self.assertEqual(conn.execute('SELECT COUNT(*) FROM components').fetchone()[0],
                                     len(CASES))


if __name__ == '__main__':
    unittest.main()
