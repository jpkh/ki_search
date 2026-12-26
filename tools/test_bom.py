"""BOM regression: passive values, stock lots, board snapshot, real wx window."""
import importlib
import importlib.util
import pathlib
import tempfile
import unittest
import wx

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('bom_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)
# A separate package alias prevents plugin registration.
ui=launcher.load_ui(ROOT/'tools'/'nonexistent-bom-test-settings.json')
core=importlib.import_module(launcher.PACKAGE+'.bom_core')
adapter=importlib.import_module(launcher.PACKAGE+'.bom_board')
dialogmod=importlib.import_module(launcher.PACKAGE+'.bom_dialog')
R='Resistor_SMD:R_0402_1005Metric'
C='Capacitor_SMD:C_0603_1608Metric'


def row(i,pn,mpn,pkg,fp,desc,qty,location='',supplier='LCSC'):
    return (i,pn,mpn,'Maker',pkg,fp,desc,qty,0,0,location,1 if location else None,
            1,'order.csv',supplier,'standard_package','','')


class BOMTest(unittest.TestCase):
    def test_exact_and_stock(self):
        components=[core.Component('R1','4.7k',R,{'LCSC':'C1'}),
                    core.Component('R2','4.7k',R,{'LCSC':'C1'})]
        rows=[row(1,'C1','RES','0402',R,'4.7kΩ Resistors',3,'BU1'),
              row(2,'C1','RES','0402',R,'4.7kΩ Resistors',6,''),
              row(3,'C1','RES','0402',R,'4.7kΩ Resistors',3,'BU2')]
        result=core.match_bom(components,rows,4)
        self.assertEqual(len(result),1)
        self.assertEqual(result[0].status,'Exact ID')
        p=result[0].candidates[0]
        self.assertEqual((p.located,p.unlocated,p.locations),(6,6,('BU1','BU2')))
        self.assertIn('Estimated located quantity below required', result[0].warnings)
        self.assertEqual(len(result[0].components),2)

    def test_passive_suggestions(self):
        rows=[row(1,'C1','RES','0402',R,'4.7kΩ Chip Resistor',12,'BU1'),
              row(2,'C2','RES2','0603','x','4.7kΩ Chip Resistor',12,'BU1'),
              row(3,'C3','CAP','0603',C,'16V 100nF X7R MLCC',10,'BU2'),
              row(4,'C4','CAP2','0603',C,'6.3V 100nF X7R MLCC',10,'BU2'),
              row(5,'C5','CAP3','0603',C,'25V 1uF X7R MLCC',10,'BU2'),
              row(6,'C6','CAP4','0603',C,'25V 0.1uF X7R MLCC',10,'BU2')]
        result=core.match_bom([core.Component('R1','4k7',R,{}),
                    core.Component('C1','100nF/16V',C,{})],rows)
        self.assertEqual(result[0].status,'Suggested')
        self.assertEqual([x.pn for x in result[0].candidates],['C1'])
        self.assertEqual({x.pn for x in result[1].candidates},{'C3','C6'})
        self.assertNotEqual(core.passive_value('1M','R'),core.passive_value('1m','R'))

    def test_conflict_and_missing_fp(self):
        c=core.Component('U1','MCU','',{'LCSC':'C1','MPN':'WRONG'})
        rows=[row(1,'C1','RIGHT','QFN','Package:QFN','IC',10,'BU1')]
        match=core.match_bom([c],rows)[0]
        self.assertEqual(match.status,'Conflict')
        self.assertFalse(match.candidates)
        self.assertIn('Missing footprint ID',match.warnings)

    def test_explicit_value_and_voltage_warning(self):
        rows=[row(1,'C1','CAP','0603',C,'6.3V 1uF X7R MLCC',10,'BU2')]
        result=core.match_bom([core.Component('C1','100nF/16V',C,{'LCSC':'C1'})],rows)[0]
        self.assertEqual(result.status,'Exact ID')
        self.assertIn('Inventory nominal value differs',result.warnings)
        self.assertIn('Inventory voltage rating below required',result.warnings)
        result=core.match_bom([core.Component('U1','CAP','Package:X',{})],rows)[0]
        self.assertEqual(result.status,'Missing') # Generic value is not a part code.
        result=core.match_bom([core.Component('U1','XYZ123','Package:X',{})],
            [row(3,'C7','XYZ123','QFN','Package:X','IC',4,'BU1')])[0]
        self.assertEqual(result.status,'Exact ID')

    def test_schematic_missing(self):
        xml=b'''<export><components><comp ref="R1"><footprint/></comp>
        <comp ref="R2"><property name="dnp"/><footprint/></comp>
        <comp ref="R3"><footprint>Device:X</footprint></comp>
        <comp ref="R4"><property name="exclude_from_board"/></comp>
        </components></export>'''
        warnings=adapter.schematic_warnings(xml,[])
        self.assertEqual(len(warnings),2)
        self.assertIn('R1: schematic symbol has no assigned footprint',warnings)
        self.assertTrue(warnings[1].startswith('R3:'))

    def test_real_kicad_and_wx(self):
        # Import pcbnew only in this test, after the standalone tests run.
        import pcbnew as p
        board=p.BOARD()
        def add(ref,dnp=False,excluded=False):
            fp=p.FOOTPRINT(board);board.Add(fp)
            fp.SetReference(ref);fp.SetValue('4.7k')
            fp.SetFPIDAsString(R)
            fp.SetDNP(dnp);fp.SetExcludedFromBOM(excluded)
            return fp
        add('R1'); add('R2',dnp=True); add('R3',excluded=True)
        s=adapter.snapshot(board)
        self.assertEqual(len(s[1]),1)
        self.assertEqual(s[2],2)
        self.assertEqual(s[1][0].footprint,R)
        app=wx.GetApp() or wx.App(False)
        d=dialogmod.BOMDialog(None,s,lambda:[])
        try:
            d.loaded([row(1,'C1','RES','0402',R,'4.7kΩ Chip Resistors',12,'BU1')],[],None)
            self.assertEqual(d.table.GetItemCount(),1)
            self.assertEqual(d.table.GetItemText(0,4),'Suggested')
            d.copies.SetValue(20); d.recalculate()
            self.assertEqual(d.table.GetItemText(0,3),'20')
            self.assertTrue('quantity below' in d.table.GetItemText(0,7))
            d.table.Select(0)
            from unittest.mock import patch
            class FakePicker:
                def __init__(self,*args): pass
                def ShowModal(self): return wx.ID_OK
                def GetSelection(self): return 0
                def Destroy(self): pass
            with patch.object(wx,'SingleChoiceDialog',FakePicker):
                d.choose()
            self.assertEqual(len(d.staged),1)
            self.assertEqual(d.table.GetItemText(0,4),'Staged')
            self.assertTrue(d.apply_btn.IsEnabled())
            d.clear()
            self.assertFalse(d.staged)
        finally:
            d.closed=True
            d.Destroy()
        with tempfile.TemporaryDirectory() as tmp:
            import json
            f=pathlib.Path(tmp)/'settings.json'
            f.write_text(json.dumps({'db_path':tmp}),encoding='utf-8')
            ui2=launcher.load_ui(f)
            importlib.import_module(launcher.PACKAGE+".importer").ensure_schema(str(pathlib.Path(tmp)/"components.db"))
            standalone=ui2.SearchDialog(None)
            plugin=ui2.SearchDialog(None,board_provider=lambda:board)
            try:
                self.assertFalse(standalone.bom_btn.IsShown())
                self.assertTrue(plugin.bom_btn.IsShown())
                wx.YieldIfNeeded()
            finally:
                standalone.Destroy();plugin.Destroy()



if __name__=='__main__':
    unittest.main()
