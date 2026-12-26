"""Part metadata tests: exact identity, review safety and purchase preservation."""
import csv
import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('metadata_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
ui=launcher.load_ui(ROOT/'tools'/'unused-test-settings.json')
importer=sys.modules[launcher.PACKAGE+'.importer']
metadata=sys.modules[launcher.PACKAGE+'.part_metadata']
backend=sys.modules[launcher.PACKAGE+'.inventory_backend']

class MetadataTest(unittest.TestCase):
    def test_exact_identity_backfill_and_safe_manual_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); db=root/'components.db'
            importer.ensure_schema(str(db))
            fp_root=root/'footprints'
            folder=fp_root/'Resistor_SMD.pretty';folder.mkdir(parents=True)
            (folder/'R_0402_1005Metric.kicad_mod').write_text('test fixture',encoding='utf-8')
            with closing(sqlite3.connect(str(db))) as conn, conn:
                conn.executemany('''INSERT INTO components
                 (lcsc_part_number,manufacture_part_number,manufacturer,package,description,
                  supplier,order_qty,order_price,unit_price)
                 VALUES (?,?,?,?,?,?,?,?,?)''',[
                     ('C_TEST','MPN-A','Maker','0402','0402 Chip Resistor','LCSC',10,1,.1),
                     ('C_TEST','MPN-A','Maker','0402','0402 Chip Resistor','LCSC',20,2,.1),
                     ('C_REVIEW','MPN-B','Maker','SOT23','Transistor','LCSC',5,1,.2),
                     ('C_CONFLICT','MPN-C','Maker','0603','0603 Chip Resistor','LCSC',2,1,.5),
                     ('C_CONFLICT','MPN-D','Maker','0402','0402 Chip Resistor','LCSC',3,1,.3)])
            review=root/'review.csv'
            with review.open('w',encoding='utf-8',newline='') as f:
                w=csv.writer(f)
                w.writerow(['Supplier','Supplier PN','MPN','Manufacturer','Package','Proposed KiCad footprint','Review status','Evidence','Lot rows'])
                w.writerow(['LCSC','C_TEST','MPN-A','maker','0402','Resistor_SMD:R_0402_1005Metric','STANDARD_PACKAGE_READY','Exact package evidence',2])
                w.writerow(['LCSC','C_REVIEW','MPN-B','maker','SOT23','Package_TO_SOT_SMD:SOT-23','REVIEW','Pin variant unclear',1])
                w.writerow(['LCSC','C_CONFLICT','MPN-C','maker','0603','Resistor_SMD:R_0603_1608Metric','STANDARD_PACKAGE_READY','Conflict',2])
            with closing(sqlite3.connect(str(db))) as conn:
                before=metadata.state_digest(conn)
                planned=metadata.import_review(conn,review,fp_root)
                self.assertEqual(planned,{'standard':1,'review':1,'skipped_existing':0,'skipped_mismatch':1})
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM part_metadata').fetchone()[0],0)
                conn.execute('BEGIN IMMEDIATE')
                self.assertEqual(metadata.import_review(conn,review,fp_root,apply=True),planned)
                conn.commit()
                self.assertEqual(metadata.state_digest(conn),before)
            result=backend.search(db,'R_0402_1005Metric')
            self.assertEqual(len(result),2)
            self.assertEqual({r[5] for r in result},{'Resistor_SMD:R_0402_1005Metric'})
            self.assertEqual({r[7] for r in result},{10,20})
            held=backend.search(db,'C_REVIEW')[0]
            self.assertEqual(held[5],'')
            self.assertEqual(held[15],'review')
            self.assertEqual(held[17],'Package_TO_SOT_SMD:SOT-23')
            self.assertEqual(sum(bool(r[5]) for r in backend.search(db,'C_CONFLICT')),0)
            rid=result[0][0]
            expected=metadata.identity('LCSC','C_TEST','MPN-A','Maker')
            with self.assertRaises(ValueError):
                metadata.set_footprint(db,rid,metadata.identity('LCSC','C_TEST','wrong','Maker'),'Resistor_SMD:R_0402_1005Metric')
            with self.assertRaises(ValueError):
                metadata.set_footprint(db,rid,expected,'invalid')
            updated='Resistor_SMD:R_0402_1005Metric_HandSolder'
            metadata.set_footprint(db,rid,expected,updated)
            with closing(sqlite3.connect(str(db))) as conn:
                self.assertEqual(metadata.import_review(conn,review,fp_root,apply=True)['skipped_existing'],2)
                conn.commit()
                self.assertEqual(metadata.state_digest(conn),before)
            self.assertEqual({r[5] for r in backend.search(db,'C_TEST')},{updated})
            newrid=importer.split_component_lot(db,rid,2,10,'C_TEST',None)
            self.assertEqual(len(backend.search(db,'C_TEST')),3)
            self.assertEqual({r[5] for r in backend.search(db,'C_TEST')},{updated})
            metadata.set_footprint(db,newrid,expected,'')
            self.assertEqual({r[5] for r in backend.search(db,'C_TEST')},{''})

    def test_legacy_readonly_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=pathlib.Path(tmp)/'components.db'
            importer.ensure_schema(str(db))
            with closing(sqlite3.connect(str(db))) as conn, conn:
                conn.execute("DROP TABLE part_metadata")
                conn.execute("INSERT INTO components(lcsc_part_number,order_qty) VALUES ('C_OLD',8)")
            self.assertEqual(backend.search(db,'C_OLD')[0][5],'')
            with closing(sqlite3.connect(str(db))) as conn:
                self.assertFalse(metadata.has_metadata(conn))

if __name__=='__main__':unittest.main()
