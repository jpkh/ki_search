"""Regression tests for the footprint picker and native-library discovery."""
import importlib.util
import pathlib
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sys
import wx

ROOT=pathlib.Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('picker_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
ui=launcher.load_ui(ROOT/'tools'/'unused-picker-settings.json')
library=sys.modules[launcher.PACKAGE+'.footprint_library']
picker=sys.modules[launcher.PACKAGE+'.footprint_picker']


class PickerTest(unittest.TestCase):
    def test_library_tables_and_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            custom=root/'Custom Space.pretty';custom.mkdir()
            (custom/'A.kicad_mod').write_text('fixture')
            (custom/'B.kicad_mod').write_text('fixture')
            nested=root/'nested';nested.write_text(
                '(fp_lib_table (lib (name "My Alias")(type "KiCad")(uri "\${TEST_DIR}/Custom Space.pretty")))'.replace('\\$','$'),
                encoding='utf-8')
            table=root/'fp-lib-table'
            table.write_text('(fp_lib_table (lib(name "Nested")(type "Table")(uri "nested"))'
              '(lib(name "Ignored")(type "KiCad")(uri "Custom Space.pretty")(disabled))'
              '(lib(name "Network")(type "KiCad")(uri "//server/sensitive.pretty")))')
            libs=library.read_libraries(table,{'TEST_DIR':str(root)})
            self.assertEqual(libs,{'My Alias':custom})
            selected,n=library.filter_choices(['My Alias:B'],['My Alias:A','My Alias:B','Other:C'],'my alias',1)
            self.assertEqual(selected,['My Alias:B'])
            self.assertEqual(n,2)

    def test_compact_suggestions_and_prefix_search(self):
        used=['Resistor_SMD:R_0402_1005Metric','Capacitor_SMD:C_0603_1608Metric']
        allfp=used+['Resistor_SMD:R_0402_1005Metric_Alternate{}'.format(i) for i in range(80)]
        allfp+=['Capacitor_SMD:C_0402_1005Metric_Alternate{}'.format(i) for i in range(80)]
        allfp+=['Button_Switch_SMD:SW_Push_Example','Package_TO_SOT_SMD:SOT-23','Package_TO_SOT_SMD:SOT-23-5',
                'Resistor_SMD:R_01005_0402Metric','Package_SO:SOIC-8_3.9x4.9mm_P1.27mm']
        choices=library.suggested_footprints('0402','0402 Chip Resistors',used,allfp)
        self.assertEqual(len(choices),26)
        self.assertEqual(choices[0],used[0])
        self.assertNotIn('Capacitor_SMD:C_0402_1005Metric_Alternate0',choices)
        self.assertNotIn('Button_Switch_SMD:SW_Push_Example',choices)
        self.assertNotIn('Resistor_SMD:R_01005_0402Metric',choices)
        self.assertEqual(library.suggested_footprints('SOIC-8','IC',[],allfp),
                         ['Package_SO:SOIC-8_3.9x4.9mm_P1.27mm'])
        sot=library.suggested_footprints('SOT-23','Transistor',[],allfp)
        self.assertEqual(sot,['Package_TO_SOT_SMD:SOT-23'])
        prefix,n=library.filter_choices(['Other:ABc','Other:Cat'],['Other:Button'],'b')
        self.assertEqual(prefix,['Other:Button','Other:ABc'])
        self.assertEqual(n,2)

    def test_native_picker_preselection_filter_and_confirmation(self):
        app=wx.App(False)
        with tempfile.TemporaryDirectory() as tmp:
            db=pathlib.Path(tmp)/'components.db'
            importer=sys.modules[launcher.PACKAGE+'.importer']
            aliases=sys.modules[launcher.PACKAGE+'.footprint_aliases']
            importer.ensure_schema(str(db))
            meta={'identity':('LCSC','C_TEST','MPN','Maker'),'package':'0402',
                  'footprint':'Resistor_SMD:R_0402_1005Metric',
                  'footprint_candidate':'Resistor_SMD:R_0402_1005Metric_HandSolder'}
            cap='Capacitor_SMD:C_0603_1608Metric'
            known=[meta['footprint'],cap]
            installed=[meta['footprint_candidate'],cap]
            dlg=picker.FootprintPicker(None,str(db),meta,installed=installed,known=known)
            try:
                self.assertEqual(dlg.chosen.GetValue(),meta['footprint'])
                self.assertEqual(dlg.visible_ids,sorted(dlg.visible_ids,key=str.casefold))
                self.assertEqual(dlg.listbox.GetItemText(dlg.listbox.GetFirstSelected()),meta['footprint'])
                i=dlg.visible_ids.index(meta['footprint'])
                self.assertEqual(dlg.listbox.GetItemText(i,1),'R_0402')
                i=dlg.visible_ids.index(cap)
                self.assertEqual(dlg.listbox.GetItemText(i,1),'C_0603')
                evt=wx.ListEvent(wx.EVT_LIST_COL_CLICK.typeId,dlg.listbox.GetId());evt.SetColumn(1)
                dlg._sort(evt);dlg._sort(evt)
                self.assertEqual([dlg.listbox.GetItemText(j,0) for j in range(len(dlg.visible_ids))],dlg.visible_ids)
                self.assertEqual(dlg.chosen.GetValue(),meta['footprint'])
                i=dlg.visible_ids.index(cap)

                class FakeAlias:
                    def __init__(self,*args): pass
                    def ShowModal(self): return wx.ID_OK
                    def GetValue(self): return 'TEST CAP'
                    def Destroy(self): pass
                # Simulate Short name column double-click on a different row:
                # only alias changes; the candidate/assignment remains intact.
                with patch.object(wx,'TextEntryDialog',FakeAlias), patch.object(dlg,'_cell',return_value=(i,1)), patch.object(dlg,'EndModal') as close:
                    dlg._left_double(SimpleNamespace(GetPosition=lambda:wx.Point(1,1)))
                    close.assert_not_called()
                self.assertEqual(dlg.chosen.GetValue(),meta['footprint'])
                self.assertEqual(aliases.read_aliases(db)[cap],'TEST CAP')
                self.assertEqual(dlg.listbox.GetItemText(dlg.visible_ids.index(cap),1),'TEST CAP')
                dlg.filter.SetValue('TEST CAP')
                self.assertEqual(dlg.visible_ids,[cap])
                dlg.filter.SetValue('handsolder')
                self.assertEqual(dlg.listbox.GetItemCount(),1)
                dlg.listbox.SetItemState(0,wx.LIST_STATE_SELECTED,wx.LIST_STATE_SELECTED)
                dlg._select(None)
                self.assertEqual(dlg.chosen.GetValue(),meta['footprint_candidate'])
                wx.CallAfter(dlg._accept,None)
                self.assertEqual(dlg.ShowModal(),wx.ID_OK)
                self.assertEqual(dlg.GetValue(),meta['footprint_candidate'])
            finally:
                dlg.Destroy()
                wx.YieldIfNeeded()
                app.Destroy()

if __name__=='__main__':unittest.main()
