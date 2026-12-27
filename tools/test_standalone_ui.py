"""Smoke-test the real standalone wx UI on a temporary database."""
import csv
import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

import wx
import wx.adv

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('standalone_launcher',
                                             ROOT / 'tools' / 'ki-search.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class StandaloneTest(unittest.TestCase):
    def test_discovers_latest_installed_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            docs = pathlib.Path(tmp)
            for version in ('9.0', '10.0', '8.0'):
                f = (docs / 'KiCad' / version / '3rdparty' / 'plugins'
                     / 'com_github_jpkh_ki-search' / launcher.SETTINGS_FILE)
                f.parent.mkdir(parents=True)
                f.write_text('{}', encoding='utf-8')
            self.assertEqual(launcher.discover_settings(docs).parts[-5], '10.0')

    def test_shared_gui_search_without_pcbnew(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = pathlib.Path(tmp)
            settings = folder / launcher.SETTINGS_FILE
            settings.write_text(json.dumps({'db_path': str(folder)}), encoding='utf-8')
            ui = launcher.load_ui(settings)
            self.assertNotIn('pcbnew', sys.modules)
            self.assertEqual(pathlib.Path(ui.load_options()['db_path']), folder)
            db = folder / 'components.db'
            source = folder / 'LCSC__WM9999999997_test.csv'
            with source.open('w', newline='', encoding='utf-8') as f:
                writer = csv.writer(f)
                writer.writerow(('LCSC Part Number','Manufacture Part Number',
                                 'Package','Quantity','Unit Price($)','Ext.Price($)','Manufacturer'))
                writer.writerow(('C_TEST','TEST0402','402',11000,'0.0009','9.90','Example Mfg'))
            importer = sys.modules[launcher.PACKAGE + '.importer']
            importer.import_csv(str(db), str(source), 'LCSC')
            app = wx.App(False)
            dialog = ui.SearchDialog(None)
            try:
                self.assertEqual(pathlib.Path(dialog.get_database_path()), db)
                dialog.search_ctrl.SetValue('C_TEST')
                dialog.on_search(None)
                self.assertEqual(dialog.result_list.GetItemCount(), 1)
                self.assertEqual(dialog._row_meta[0]['order_qty'], 11000)
                self.assertEqual(dialog.result_list.GetItemText(0, 3), '0402')
                md=sys.modules[launcher.PACKAGE+'.part_metadata']
                ident=dialog._row_meta[0]['identity']
                self.assertTrue(all(ident))
                md.set_footprint(str(db),dialog._row_meta[0]['rowid'],ident,'Resistor_SMD:R_0402_1005Metric')
                dialog.search_ctrl.SetValue('R_0402_1005Metric')
                dialog.on_search(None)
                self.assertEqual(dialog.result_list.GetItemCount(),1)
                self.assertEqual(dialog.result_list.GetItemText(0,4),'R_0402')
                self.assertEqual(dialog._row_meta[0]['footprint'],'Resistor_SMD:R_0402_1005Metric')
                dialog.options['show_source_tooltip']=False
                self.assertIn('Resistor_SMD:R_0402_1005Metric',
                              dialog._result_tooltip(dialog._row_meta[0]))
                self.assertNotIn('Source:',dialog._result_tooltip(dialog._row_meta[0]))
                self.assertEqual(ui.display_footprint_id('Capacitor_SMD:C_0603_1608Metric',dialog._footprint_aliases),'C_0603')
                self.assertEqual(ui.display_footprint_id('Package_SO:SOIC-8_3.9x4.9mm_P1.27mm',dialog._footprint_aliases),
                                 'Package_SO:SOIC-8_3.9x4.9mm_P1.27mm')
                self.assertEqual(ui.display_footprint_id('jD_ICs:Custom_5Pin',dialog._footprint_aliases),'jD_ICs:Custom_5Pin')
                self.assertEqual(ui.display_footprint_id('',dialog._footprint_aliases),'')
                # Exercise the actual GUI handler without a blocking modal.
                real_dialog = wx.NumberEntryDialog
                class FakeNumberDialog:
                    def __init__(self, *args): pass
                    def ShowModal(self): return wx.ID_OK
                    def GetValue(self): return 1000
                    def Destroy(self): pass
                wx.NumberEntryDialog = FakeNumberDialog
                try:
                    dialog.on_split_quantity(0)
                finally:
                    wx.NumberEntryDialog = real_dialog
                self.assertEqual(dialog.result_list.GetItemCount(), 2)
                self.assertEqual(sorted(r['order_qty'] for r in dialog._row_meta),
                                 [1000,10000])
                qty_col=next(i for i,c in enumerate(dialog.columns) if c[0]=='order_qty')
                evt=wx.ListEvent(wx.EVT_LIST_COL_CLICK.typeId,dialog.result_list.GetId());evt.SetColumn(qty_col)
                dialog.on_result_sort(evt)
                self.assertEqual([r['order_qty'] for r in dialog._row_meta],[1000,10000])
                self.assertEqual([dialog.result_list.GetItemText(i,qty_col) for i in range(2)],['1000','10000'])
                dialog.on_result_sort(evt)
                self.assertEqual([r['order_qty'] for r in dialog._row_meta],[10000,1000])

                self.assertEqual({row['footprint'] for row in dialog._row_meta},{'Resistor_SMD:R_0402_1005Metric'})
                # Invoke the real edit handler with a selected footprint; all
                # visible lots update immediately without losing the search.
                old_picker=ui.FootprintPicker
                class FakePicker:
                    def __init__(self,*args): pass
                    def ShowModal(self): return wx.ID_OK
                    def GetValue(self): return 'Resistor_SMD:R_0402_1005Metric_HandSolder'
                    def Destroy(self): pass
                ui.FootprintPicker=FakePicker
                try:
                    dialog.on_edit_footprint(0)
                finally:
                    ui.FootprintPicker=old_picker
                self.assertEqual(dialog.result_list.GetItemCount(),2)
                self.assertEqual({row['footprint'] for row in dialog._row_meta},
                                 {'Resistor_SMD:R_0402_1005Metric_HandSolder'})
                exact='Resistor_SMD:R_0402_1005Metric_HandSolder'
                self.assertEqual({dialog.result_list.GetItemText(i,4) for i in range(2)},{exact})
                from unittest.mock import patch
                class AliasDialog:
                    value='R0402 Hand'
                    def __init__(self,*args): pass
                    def ShowModal(self): return wx.ID_OK
                    def GetValue(self): return self.value
                    def Destroy(self): pass
                with patch.object(wx,'TextEntryDialog',AliasDialog):
                    dialog.on_edit_footprint_alias(0)
                    self.assertEqual({dialog.result_list.GetItemText(i,4) for i in range(2)},{'R0402 Hand'})
                    self.assertEqual({row['footprint'] for row in dialog._row_meta},{exact})
                    dialog.search_ctrl.SetValue('R0402 Hand')
                    dialog.on_search(None)
                    self.assertEqual(dialog.result_list.GetItemCount(),2)
                    AliasDialog.value=''
                    dialog.on_edit_footprint_alias(0)
                    self.assertEqual({dialog.result_list.GetItemText(i,4) for i in range(2)},{exact})
                aliases=sys.modules[launcher.PACKAGE+'.footprint_aliases']
                default='Resistor_SMD:R_0402_1005Metric'
                aliases.set_alias(db,default,'')
                importer.ensure_schema(str(db))
                self.assertNotIn(default,aliases.read_aliases(db))
                wx.YieldIfNeeded()
            finally:
                dialog.Destroy()
                wx.YieldIfNeeded()
                app.Destroy()


if __name__ == '__main__':
    unittest.main()
