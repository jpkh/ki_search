"""Real standalone wx entry point plus transactional loopback test server."""
import argparse, importlib.util, json, os, pathlib, sqlite3, sys, tempfile, threading, time, unittest
from contextlib import closing
from unittest.mock import patch
import wx
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server'))
import inventory_server as srv
import write_api
from test_server import fixture
spec=importlib.util.spec_from_file_location('remote_write_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)

class RemoteWriteUI(unittest.TestCase):
    def test_editing_using_native_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);source=root/'source.db';fixture(source);original=source.read_bytes()
            data=root/'server';srv.init(argparse.Namespace(source=source,data_dir=data,bind='127.0.0.1',port=18766,allow_private_http=False,enable_write=True))
            target=data/'components.db';token=(data/'write-token.txt').read_text();read=(data/'read-token.txt').read_text()
            server=srv.Server(('127.0.0.1',0),write_api.make_handler(target,read,token))
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            url='http://127.0.0.1:'+str(server.server_address[1]);settings=root/'settings.json'
            settings.write_text(json.dumps({'db_mode':'remote','remote_url':url,'db_path':str(root/'forbidden-local')}))
            ui=launcher.load_ui(settings);backend=sys.modules[launcher.PACKAGE+'.inventory_backend']
            cfg=sys.modules[launcher.PACKAGE+'.client_config'];backend.set_session_token(url,False,token)
            client=backend.RemoteInventory(url);app=wx.App(False);dlg=ui.SearchDialog(None)
            def wait(pred):
                until=time.monotonic()+8
                while time.monotonic()<until and not pred():wx.YieldIfNeeded();time.sleep(.02)
                self.assertTrue(pred(),'Timed out waiting for GUI result')
            try:
                wait(lambda:dlg._remote_writable and dlg.import_btn.IsEnabled() and dlg.scanqr_btn.IsEnabled())
                dlg.search_ctrl.SetValue('C_TEST');dlg.on_search(None)
                wait(lambda:dlg.result_list.GetItemCount()==1 and dlg._can_remote_edit(0))
                with patch.object(ui.EditLocationDialog,'ShowModal',return_value=wx.ID_OK),patch.object(ui.EditLocationDialog,'get_location',return_value=2):dlg.on_edit_location(0)
                wait(lambda:not dlg._remote_busy and len(dlg._row_meta)==1 and dlg._row_meta[0]['location_id']==2 and dlg._can_remote_edit(0))
                with patch.object(ui.FootprintPicker,'ShowModal',return_value=wx.ID_OK),patch.object(ui.FootprintPicker,'GetValue',return_value='Resistor_SMD:R_0402_1005Metric'):dlg.on_edit_footprint(0)
                wait(lambda:not dlg._remote_busy and len(dlg._row_meta)==1 and dlg._row_meta[0]['footprint']=='Resistor_SMD:R_0402_1005Metric' and dlg._can_remote_edit(0))
                class Number:
                    def __init__(self,*args):pass
                    def ShowModal(self):return wx.ID_OK
                    def GetValue(self):return 1000
                    def Destroy(self):pass
                with patch.object(wx,'NumberEntryDialog',Number):dlg.on_split_quantity(0)
                wait(lambda:not dlg._remote_busy and len(dlg._row_meta)==2 and dlg._can_remote_edit(0))
                self.assertEqual(sorted(r['order_qty'] for r in dlg._row_meta),[1000,10000])
                sd=ui.SettingsDialog(dlg,dlg.options,dlg.get_database_path())
                try:
                    wait(lambda:sd._remote_editable)
                    sd.loc_code_ctrl.SetValue('NEW_UI');sd.loc_name_ctrl.SetValue('UI test');sd.on_loc_add(None)
                    wait(lambda:sd._remote_editable and any(r[1]=='NEW_UI' for r in sd._loc_rows))
                    row=next(i for i,r in enumerate(sd._loc_rows) if r[1]=='NEW_UI');sd._fill_loc_fields(row);sd.loc_name_ctrl.SetValue('Updated UI');sd.on_loc_update(None)
                    wait(lambda:sd._remote_editable and any(r[1:3]==['NEW_UI','Updated UI'] for r in sd._loc_rows))
                finally:sd.Destroy()
                if os.name=='nt':
                    with patch.object(cfg,'config_dir',return_value=root/'private-config'):
                        cfg.save_credential(url,token);self.assertEqual(cfg.load_credential(url),token)
                        self.assertNotIn(token.encode(),cfg.credential_path(url).read_bytes());cfg.clear_credential(url);self.assertEqual(cfg.load_credential(url),'')
                self.assertFalse((root/'forbidden-local').exists());self.assertNotIn(token,settings.read_text());self.assertEqual(source.read_bytes(),original)
            finally:dlg.Destroy();server.shutdown();server.server_close();worker.join()

if __name__=='__main__':unittest.main()
