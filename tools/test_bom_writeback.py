"""Safety regression for BOM schematic field writeback."""
import importlib
import importlib.util
import pathlib
import tempfile
import unittest
from unittest.mock import patch

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('writeback_launcher',ROOT/'tools/ki-search.py')
launcher=importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
ui=launcher.load_ui(ROOT/'tools'/'nonexistent-writeback-test-settings.json')
core=importlib.import_module(launcher.PACKAGE+'.bom_core')
writer=importlib.import_module(launcher.PACKAGE+'.bom_writeback')
R='Resistor_SMD:R_0402_1005Metric'


def symbol(ref='R1',uid='s1',prefix='/root',value='10k',extra=''):
    return ('(symbol (lib_id "Device:R") (at 5 5 0) (unit 1) (uuid "'+uid+'")'
            ' (property "Reference" "'+ref+'") (property "Value" "'+value+'")'
            ' (property "Footprint" "'+R+'") '+extra+
            ' (instances (project "main" (path "'+prefix+'" (reference "'+ref+'") (unit 1)))))')


def sheet(uid,file):
    return '(sheet (uuid "'+uid+'") (property "Sheetfile" "'+file+'"))'


def root(symbols,uid='root'):
    return '(kicad_sch (uuid "'+uid+'") '+symbols+')'


def part(ref='R1',path='/root/s1',value='10k',fields=None):
    return core.Component(ref,value,R,fields or {},path)


def candidate(supplier='LCSC',pn='C_TEST'):
    return core.Candidate(supplier,pn,'TEST-MPN','Test Maker','0402',R,
                          'test only',5,0,('BU1',),'manual')


class WritebackTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.folder=pathlib.Path(self.temp.name)
        self.board=self.folder/'main.kicad_pcb'
        self.sch=self.board.with_suffix('.kicad_sch')
        self.original=root(symbol()).encode()
        self.sch.write_bytes(self.original)

    def tearDown(self):
        self.temp.cleanup()

    def test_reject_known_regulator_mismatch_before_writeback(self):
        fp='Package_TO_SOT_SMD:SOT-23-5'
        self.sch.write_text(root(symbol(ref='U11',value='LDO 0.9v').replace(R,fp)))
        original=self.sch.read_bytes()
        c=core.Component('U11','LDO 0.9v',fp,{},'/root/s1')
        p=core.Candidate('LCSC','C668215','TP4054','UMW','SOT-23-5L','','Battery Chargers ICs',10,0,(),'manual')
        with self.assertRaisesRegex(ValueError,'not a linear regulator'):
            writer.prepare(str(self.board),[(c,p)])
        p=core.Candidate('LCSC','C23380830','AP2112K-3.3TRG1','TECH PUBLIC','SOT-23-5','','3.3V Fixed LDO',10,0,(),'manual')
        with self.assertRaisesRegex(ValueError,'output voltage differs'):
            writer.prepare(str(self.board),[(c,p)])
        self.assertEqual(self.sch.read_bytes(),original)

    def test_grouped_lot_conflicting_nominal_blocks_writeback(self):
        self.sch.write_text(root(symbol(value='75R')))
        original=self.sch.read_bytes()
        rows=[(1,'C1','RES','Maker','0402',R,'75\u03a9 Resistor',100,0,0,'BU1',1,1,'order1.csv','LCSC','','',''),
              (2,'C1','RES','Maker','0402',R,'100\u03a9 Resistor',100,0,0,'BU1',1,2,'order2.csv','LCSC','','','')]
        p=core.catalog(rows)[0]
        self.assertTrue(p.metadata_warning)
        with self.assertRaisesRegex(ValueError,'nominal value differs'):
            writer.prepare(str(self.board),[(part(value='75R'),p)])
        self.assertEqual(self.sch.read_bytes(),original)

    def test_preview_apply_and_preserve_footprint(self):
        plan=writer.prepare(str(self.board),[(part(),candidate())])
        self.assertEqual(self.sch.read_bytes(),self.original)
        self.assertEqual({name for ref,name,old,new in plan.changes},{'MPN','LCSC','Manufacturer'})
        self.assertIn(b'(property "Footprint" "'+R.encode()+b'")',plan.updated[self.sch])
        with patch.object(writer,'validate'):
            backup=writer.apply(plan)
        self.assertEqual((backup/self.sch.name).read_bytes(),self.original)
        self.assertEqual(self.sch.read_bytes(),plan.updated[self.sch])
        self.assertFalse(self.board.exists())

    def test_unrelated_duplicate_normalized_fields_preserved(self):
        extras='(property "Notes" "a") (property "notes" "b") (property "" "unused")'
        self.sch.write_text(root(symbol(extra=extras)+symbol(ref='R2',uid='s2',extra='(property "MPN" "X") (property "mpn" "Y")')))
        original=self.sch.read_bytes()
        plan=writer.prepare(str(self.board),[(part(),candidate())])
        self.assertIn(extras.encode(),plan.updated[self.sch])
        self.assertIn(b'(property "MPN" "X") (property "mpn" "Y")',plan.updated[self.sch])
        self.assertEqual(self.sch.read_bytes(),original)
        with self.assertRaisesRegex(ValueError,'R2: ambiguous MPN'):
            writer.prepare(str(self.board),[(part(ref='R2',path='/root/s2'),candidate())])

    def test_stage_bom_exclusion_only(self):
        flags='(in_bom yes) (dnp no) (on_board yes)'
        self.sch.write_text(root(symbol(extra=flags)+symbol(ref='R2',uid='s2',extra=flags)))
        original=self.sch.read_bytes()
        plan=writer.prepare(str(self.board),[(part(),candidate())],[part(ref='R2',path='/s2')])
        self.assertIn(('R2','Exclude from BOM','No','Yes'),plan.changes)
        self.assertEqual(plan.exclusions,('R2',))
        self.assertEqual(self.sch.read_bytes(),original)
        self.assertIn(b'(in_bom no) (dnp no) (on_board yes)',plan.updated[self.sch])
        self.assertEqual(plan.updated[self.sch].count(b'(in_bom no)'),1)
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(),candidate())],[part(path='/s1')])
        for bad in ('(in_bom no) (dnp no) (on_board yes)', '(in_bom yes) (dnp yes) (on_board yes)', '(in_bom yes) (dnp no) (on_board no)', '(in_bom yes)'):
            self.sch.write_text(root(symbol(extra=bad)))
            with self.assertRaises(ValueError):
                writer.prepare(str(self.board),[],[part()])

    def test_native_exclusion_validation(self):
        import xml.etree.ElementTree as ET
        before=ET.fromstring('<export><components><comp ref="R1"><value>10k</value></comp></components><nets><net><node ref="R1"/></net></nets></export>')
        after=ET.fromstring('<export><components><comp ref="R1"><value>10k</value><property name="exclude_from_bom"/></comp></components><nets><net><node ref="R1"/></net></nets></export>')
        writer.check_exclusions(before,after,('R1',))
        with self.assertRaises(ValueError):
            writer.check_exclusions(before,before,('R1',))
        self.assertEqual(writer.structural(before,{'R1':{'exclude_from_bom'}}),writer.structural(after,{'R1':{'exclude_from_bom'}}))

    def test_native_rootless_uuid_paths(self):
        plan=writer.prepare(str(self.board),[(part(path='/s1'),candidate())])
        self.assertIn(('R1','LCSC','','C_TEST'),plan.changes)
        with self.assertRaisesRegex(ValueError,'unique matching schematic UUID'):
            writer.prepare(str(self.board),[(part(path='/s1'),candidate()),(part(),candidate())])
        for path in ('/wrong/s1','/wrong/root/s1','/',''):
            with self.assertRaisesRegex(ValueError,'unique matching schematic UUID'):
                writer.prepare(str(self.board),[(part(path=path),candidate())])
        # Two representations mapping to distinct targets remain ambiguous.
        sub=self.folder/'sub.kicad_sch'
        sub.write_text(root(symbol(ref='R2',prefix='/root/root'),'subroot'))
        self.sch.write_text(root(symbol()+sheet('root','sub.kicad_sch')))
        with self.assertRaisesRegex(ValueError,'unique matching schematic UUID'):
            writer.prepare(str(self.board),[(part(),candidate())])

    def test_reject_stale_lock_and_wrong_uuid(self):
        for c in (part(path='/root/wrong'),part(value='100k'),part(ref='R2')):
            with self.assertRaises(ValueError):
                writer.prepare(str(self.board),[(c,candidate())])
        lock=self.folder/'~main.kicad_sch.lck'
        lock.write_text('test')
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(),candidate())])
        lock.unlink()
        plan=writer.prepare(str(self.board),[(part(),candidate())])
        self.sch.write_bytes(self.original+b'\n')
        with self.assertRaises(ValueError):
            writer.apply(plan)
        self.assertEqual(self.sch.read_bytes(),self.original+b'\n')

    def test_reject_stale_metadata_and_multiunit(self):
        self.sch.write_text(root(symbol(extra='(property "MPN" "NEWER")')))
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(),candidate())])
        self.sch.write_text(root(symbol()+symbol(uid='s2')))
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(),candidate())])

    def test_unique_subsheet_and_repeated_sheet_protection(self):
        sub=self.folder/'sub.kicad_sch'
        sub.write_text(root(symbol(prefix='/root/sh'),'subroot'))
        self.sch.write_text(root(sheet('sh','sub.kicad_sch')))
        plan=writer.prepare(str(self.board),[(part(path='/root/sh/s1'),candidate())])
        self.assertEqual(list(plan.updated),[sub])
        rootless=writer.prepare(str(self.board),[(part(path='/sh/s1'),candidate())])
        self.assertEqual(rootless.updated,plan.updated)
        self.sch.write_text(root(sheet('sh','sub.kicad_sch')+sheet('sh2','sub.kicad_sch')))
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(path='/root/sh/s1'),candidate())])

    def test_other_supplier_and_preserve_existing_fields(self):
        self.sch.write_text(root(symbol(extra='(property "MPN" "TEST-MPN") (property "LCSC" "C_EXISTING")')))
        c=part(fields={'MPN':'TEST-MPN','LCSC':'C_EXISTING'})
        plan=writer.prepare(str(self.board),[(c,candidate('DK','DK_TEST'))])
        self.assertNotIn(('R1','MPN','TEST-MPN','TEST-MPN'),plan.changes)
        self.assertIn(('R1','DigiKey','','DK_TEST'),plan.changes)
        self.assertIn(b'(property "LCSC" "C_EXISTING")',plan.updated[self.sch])

    def test_incompatible_package_cannot_apply(self):
        from dataclasses import replace
        with self.assertRaises(ValueError):
            writer.prepare(str(self.board),[(part(),replace(candidate(),package='0603'))])
        self.assertEqual(self.sch.read_bytes(),self.original)

    def test_partial_failure_restores_written_file(self):
        sub=self.folder/'sub.kicad_sch'
        sub.write_text(root(symbol(ref='R2',uid='s2',prefix='/root/sh'),'subroot'))
        self.sch.write_text(root(symbol()+sheet('sh','sub.kicad_sch')))
        plan=writer.prepare(str(self.board),[(part(),candidate()),
                    (part(ref='R2',path='/root/sh/s2'),candidate())])
        original=writer.atomic_write
        calls=[]
        def fail_second(p,data):
            calls.append(p)
            if len(calls)==2:
                raise OSError('synthetic failure')
            original(p,data)
        with patch.object(writer,'validate'),patch.object(writer,'atomic_write',side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                writer.apply(plan)
        for p,raw in plan.original.items():
            self.assertEqual(p.read_bytes(),raw)


if __name__=='__main__':
    unittest.main()
