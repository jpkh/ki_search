"""Exact-value filtering and native sortable identity regression."""
import importlib,importlib.util,pathlib,unittest
from unittest.mock import patch
import wx
ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('query_launcher',ROOT/'tools/ki-search.py')
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
launcher.load_ui(ROOT/'tools/nonexistent-query-settings.json')
core=importlib.import_module(launcher.PACKAGE+'.bom_core')
query=importlib.import_module(launcher.PACKAGE+'.inventory_query')
picker=importlib.import_module(launcher.PACKAGE+'.bom_part_picker')


def row(i,pn,mpn,pkg,desc,qty,location=''):
    return (i,pn,mpn,'Maker',pkg,'',desc,qty,0,0,location,1 if location else None,1,'order.csv','LCSC','','','')


class QueryTest(unittest.TestCase):
    def fixtures(self):
        return [row(1,'C_ZERO','ZERO','0402','0\u03a9 Chip Resistor',100,'BU1'),
                row(2,'C_10','FRC0402F10R0TS','0402','10\u03a9 Chip Resistor',200),
                row(3,'C_CAP','CAP0R','0402','100nF MLCC',30),
                row(4,'C_Z6','ZERO6','0603','0\u03a9 Thick Film Resistors',1000),
                row(5,'C_IND','IND','1008','1.5\u00b5H Fixed Inductors',100),
                row(6,'C_Z2','Z2','0402','0 ohms Jumper',20,'PNP2')]

    def test_exact_value_package_tokens(self):
        rows=self.fixtures()
        for q in ('0R 0402','0402 0R','0 \u03a9 0402','0 ohms 0402'):
            self.assertEqual({r[1] for r in query.filter_rows(rows,q)},{'C_ZERO','C_Z2'},q)
        self.assertEqual({r[1] for r in query.filter_rows(rows,'0R')},{'C_ZERO','C_Z2','C_Z6'})
        self.assertEqual([r[1] for r in query.filter_rows(rows,'100nF 0402')],['C_CAP'])
        self.assertEqual([r[1] for r in query.filter_rows(rows,'1.5uH 1008')],['C_IND'])
        self.assertEqual([r[1] for r in query.filter_rows(rows,'1500nH 1008')],['C_IND'])
        self.assertEqual([r[1] for r in query.filter_rows(rows,'0R 0402 PNP2')],['C_Z2'])
        self.assertTrue(query.structured('0R'))
        self.assertFalse(query.structured('C_ZERO'))

    def test_full_inventory_search_from_candidate_and_width_persistence(self):
        import tempfile,json
        settings=importlib.import_module(launcher.PACKAGE+'.settings')
        rs=[row(1,'C33','AP2112K-3.3TRG1','SOT-23-5','3.3V Positive Fixed LDO',10),
            row(2,'C18','AP2112K-1.8TRG1','SOT-25','1.8V Positive Fixed LDO',10),
            row(3,'C12','AP2112K-1.2TRG1','SOT-25','Fixed 1.2V Positive 6V LDO',10),
            row(4,'C_WRONG','TP4054','SOT-23-5','Battery Chargers ICs',10)]
        ti=list(row(5,'C2861883','TLV75709PDBVR','SOT-23-5','Linear Voltage Regulator IC Positive Fixed 1 Output',10));ti[3]='TI';rs.append(tuple(ti))
        parts=core.catalog(rs)
        self.assertEqual({p.pn for p in query.filter_parts(parts,'AP2112*')},{'C12','C18','C33'})
        for q in ('LDO 0.9V','LDO 900mV'):
            self.assertEqual([p.pn for p in query.filter_parts(parts,q)],['C2861883'])
            self.assertEqual([r[1] for r in query.filter_rows(rs,q)],['C2861883'])
        app=wx.GetApp() or wx.App(False)
        with tempfile.TemporaryDirectory() as td:
            opt=pathlib.Path(td)/'settings.json';opt.write_text(json.dumps({'db_path':'test-folder'}),encoding='utf-8')
            with patch.object(settings,'_settings_file_override',str(opt)):
                d=picker.PartPicker(None,'U10',parts[:1],all_parts=parts)
                try:
                    self.assertEqual([p.pn for p in d.shown],['C33'])
                    d.search.SetValue('AP2112*');wx.YieldIfNeeded()
                    self.assertTrue(d.all_check.GetValue())
                    self.assertEqual({p.pn for p in d.shown},{'C12','C18','C33'})
                    d.table.SetColumnWidth(5,83)
                    resize=wx.ListEvent(wx.EVT_LIST_COL_END_DRAG.typeId,d.table.GetId());resize.SetColumn(5)
                    d.on_column_resize(resize)
                finally:d.Destroy()
                d2=picker.PartPicker(None,'U11',parts,'LDO 0.9V')
                try:
                    self.assertEqual(d2.table.GetColumnWidth(5),83)
                    self.assertEqual([p.pn for p in d2.shown],['C2861883'])
                    self.assertEqual(json.loads(opt.read_text())['db_path'],'test-folder')
                finally:d2.Destroy()

    def test_grouped_picker_matches_original_lots(self):
        rs=[row(1,'C25133','0402WGF750JTCE','0402','75\u03a9 Thick Film Resistors',10000),
            row(2,'C25133','0402WGF750JTCE','0402','75\u03a9 Thick Film Resistor',10000),
            row(3,'C25133','0402WGF750JTCE','0402','75\u03a9 Thick Film Resistor',11000),
            row(4,'C4275','OTHER75','0603','75\u03a9 50V Resistor',5000),
            row(5,'C4275','OTHER75','0603','75\u03a9 75V Resistor',5000),
            row(6,'C_CONFLICT','WRONG','0603','75\u03a9 Resistor',40),
            row(7,'C_CONFLICT','WRONG','0402','100\u03a9 Resistor',50)]
        ps=core.catalog(rs)
        for q in ('75R','75R 0402','0402 75R','75R 0603','C25133','100R 0402'):
            self.assertEqual({r[1] for r in query.filter_rows(rs,q)},{p.pn for p in query.filter_parts(ps,q)},q)
        self.assertEqual([p.pn for p in query.filter_parts(ps,'75R 0402')],['C25133'])
        self.assertEqual(query.filter_parts(ps,'75R 0402')[0].unlocated,31000)
        app=wx.GetApp() or wx.App(False)
        d=picker.PartPicker(None,'R17,R35',ps,'75R')
        try:
            self.assertEqual({p.pn for p in d.shown},{'C25133','C4275','C_CONFLICT'})
            d.search.SetValue('75R 0402');wx.YieldIfNeeded()
            self.assertEqual([p.pn for p in d.shown],['C25133'])
            self.assertEqual(d.table.GetItemText(0,7),'31000')
        finally:d.Destroy()

    def test_native_candidate_sort_and_selection(self):
        app=wx.GetApp() or wx.App(False)
        d=picker.PartPicker(None,'R1',core.catalog(self.fixtures()),'0R 0402')
        try:
            self.assertEqual(len(d.shown),2)
            def sort(col):
                e=wx.ListEvent(wx.EVT_LIST_COL_CLICK.typeId,d.table.GetId());e.SetColumn(col);d.on_sort(e)
            sort(6)
            self.assertEqual([p.pn for p in d.shown],['C_Z2','C_ZERO'])
            self.assertEqual([d.table.GetItemText(i,6) for i in range(2)],['20','100'])
            sort(6)
            self.assertEqual([p.pn for p in d.shown],['C_ZERO','C_Z2'])
            d.table.Select(1)
            with patch.object(d,'EndModal') as close:
                d.accept();close.assert_called_once_with(wx.ID_OK)
            self.assertEqual(d.GetValue().pn,'C_Z2')
            d.search.SetValue('0R 0603');d.refresh()
            self.assertEqual([p.pn for p in d.shown],['C_Z6'])
            self.assertEqual(d.table.GetItemText(0,1),'C_Z6')
        finally:d.Destroy()

if __name__=='__main__':unittest.main()
