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
                self.assertEqual(dialog.result_list.GetItemText(0,4),'Resistor_SMD:R_0402_1005Metric')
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
                self.assertEqual({dialog.result_list.GetItemText(i,4) for i in range(2)},
                                 {'Resistor_SMD:R_0402_1005Metric_HandSolder'})
                wx.YieldIfNeeded()
            finally:
                dialog.Destroy()
                wx.YieldIfNeeded()
                app.Destroy()


if __name__ == '__main__':
    unittest.main()
