"""Regression tests for independent physical lots; temporary DB only."""
import csv
from contextlib import closing
import importlib.util
import pathlib
import sqlite3
import tempfile
import unittest

from test_package_import import importer, ROOT

spec = importlib.util.spec_from_file_location('qrscan_lot_test',
                                             ROOT / 'plugins' / 'qrscan_core.py')
qr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qr)


class SplitLotTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = pathlib.Path(self.temp.name)
        self.db = str(self.folder / 'components.db')
        importer.ensure_schema(self.db)
        source = self.folder / 'LCSC__WM9999999998_test.csv'
        with source.open('w', newline='', encoding='utf-8-sig') as f:
            writer = csv.writer(f)
            writer.writerow(('LCSC Part Number', 'Manufacture Part Number',
                             'Manufacturer', 'Customer NO.', 'Package',
                             'Description', 'RoHS', 'Quantity',
                             'Min/Mult Order Qty.', 'Unit Price($)', 'Ext.Price($)'))
            writer.writerow(('C_TEST', 'TEST0402', 'Test maker', 'test customer',
                             '0402', 'Test resistor', 'YES', 11000, '1000',
                             '0.0009', '9.90'))
        importer.import_csv(self.db, str(source), 'LCSC')
        with closing(sqlite3.connect(self.db)) as conn:
            self.rowid, self.import_id = conn.execute(
                'SELECT rowid, import_id FROM components').fetchone()
            self.oldloc = conn.execute("SELECT id FROM locations WHERE code='R01'").fetchone()[0]
            self.newloc = conn.execute("SELECT id FROM locations WHERE code='BU1'").fetchone()[0]
        importer.set_component_location(self.db, self.rowid, self.oldloc)

    def split(self, qty, expected=11000, rowid=None):
        return importer.split_component_lot(self.db, rowid or self.rowid, qty,
                                            expected, 'C_TEST', self.import_id)

    def read_rows(self):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(
                'SELECT rowid,order_qty,order_price,unit_price,location_id,'
                'location,lcsc_part_number,manufacture_part_number,manufacturer,'
                'customer_no,package,description,rohs,min_mult_order_qty,'
                'supplier,import_id,schema_version FROM components ORDER BY rowid').fetchall()

    def test_reel_and_bag(self):
        original = self.read_rows()[0]
        new_id = self.split(1000)
        a,b = self.read_rows()
        self.assertEqual((a[0], a[1], a[4]), (self.rowid, 10000, self.oldloc))
        self.assertEqual((b[0], b[1], b[4]), (new_id, 1000, None))
        self.assertEqual(a[2], 9.0)
        self.assertEqual(b[2], 0.9)
        self.assertAlmostEqual(a[2]+b[2], original[2])
        self.assertEqual(a[3], b[3])
        self.assertEqual(a[6:], b[6:])
        self.assertEqual(a[6:], original[6:])
        importer.set_component_location(self.db, new_id, self.newloc)
        self.assertEqual([r[4] for r in self.read_rows()], [self.oldloc, self.newloc])
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT rows_added FROM imports').fetchone(), (1,))
            matches = qr.find_candidates(conn, 'C_TEST', '')
            exact,_ = qr.narrow_candidates(matches, 'WM9999999998', 1000)
            self.assertEqual([r['rowid'] for r in exact], [new_id])

    def test_invalid_or_stale_split_is_atomic(self):
        before = self.read_rows()
        for qty in (0,-1,11000,11001,1.5,True):
            with self.subTest(qty=qty), self.assertRaises(ValueError):
                self.split(qty)
        with self.assertRaises(ValueError):
            self.split(1000, expected=10999)
        with self.assertRaises(ValueError):
            importer.split_component_lot(self.db, self.rowid, 1000, 11000,
                                         'OTHER_PART', self.import_id)
        self.assertEqual(self.read_rows(), before)
        self.split(1000)
        after = self.read_rows()
        with self.assertRaises(ValueError):
            self.split(1000)
        self.assertEqual(self.read_rows(), after)

    def test_equal_split_qr_requires_one_lot(self):
        self.split(5500)
        line = '{pc:C_TEST,on:WM9999999998,qty:5500}'
        before = self.read_rows()
        session = qr.ScanSession(self.db, self.newloc, 'BU1', dry_run=False)
        try:
            msgs, prompt = session.submit(line)
            self.assertIsNotNone(prompt)
            self.assertEqual(self.read_rows(), before)
            session.submit('2')
            self.assertEqual([r[4] for r in self.read_rows()], [self.oldloc, self.newloc])
        finally:
            session.close()
        before = self.read_rows()
        session = qr.ScanSession(self.db, self.newloc, 'BU1', auto_yes=True)
        try:
            msgs, prompt = session.submit(line)
            self.assertIsNone(prompt)
            self.assertIn('no rows changed', ' '.join(msgs).lower())
            self.assertEqual(self.read_rows(), before)
        finally:
            session.close()

    def test_repeated_split_preserves_sum(self):
        self.split(1000)
        self.split(250, expected=10000)
        rows = self.read_rows()
        self.assertEqual(sum(r[1] for r in rows), 11000)
        self.assertAlmostEqual(sum(r[2] for r in rows), 9.9)
        self.assertEqual({r[15] for r in rows}, {self.import_id})


if __name__ == '__main__':
    unittest.main()
