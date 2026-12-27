"""Regression test for the staged local/remote inventory workflow."""
from contextlib import closing
import importlib.util
import json
import os
import pathlib
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import wx

ROOT = pathlib.Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('remote_launcher', ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class RemoteInventoryTest(unittest.TestCase):
    def test_api_and_real_standalone_dialog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            settings=root/'settings.json'
            db=root/'components.db'
            settings.write_text(json.dumps({'db_path':str(root)}),encoding='utf-8')
            ui=launcher.load_ui(settings)
            importer=sys.modules[launcher.PACKAGE+'.importer']
            backend=sys.modules[launcher.PACKAGE+'.inventory_backend']
            importer.ensure_schema(str(db))
            with closing(sqlite3.connect(str(db))) as conn, conn:
                conn.execute("""INSERT INTO components
                   (lcsc_part_number,manufacture_part_number,package,description,
                   order_qty,supplier,location_id) VALUES (?,?,?,?,?,?,?)""",
                   ('C_TEST','TEST0603','0603','MCU test',5,'LCSC',1001))
            source_bytes=db.read_bytes()
            token='unit-test-token'
            original_token=os.environ.get(backend.TOKEN_ENV)
            os.environ[backend.TOKEN_ENV]=token
            server=ThreadingHTTPServer(('127.0.0.1',0),backend.make_handler(db,token))
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            url='http://127.0.0.1:{}'.format(server.server_address[1])
            try:
                client=backend.RemoteInventory(url)
                self.assertEqual(client.status()['total'],1)
                self.assertEqual(client.search('C_TEST')[0][7],5)
                self.assertEqual(client.search('R01')[0][1],'C_TEST')
                aliases=client.footprint_aliases()
                self.assertEqual(aliases['Resistor_SMD:R_0603_1608Metric'],'R_0603')
                with self.assertRaises(HTTPError) as err:
                    urlopen(url+'/v2/footprint-aliases')
                self.assertEqual(err.exception.code,401)
                locations=client.locations()
                self.assertTrue(any(row[1]=='R01' for row in locations))
                with self.assertRaises(HTTPError) as err:
                    urlopen(url+'/v2/locations')
                self.assertEqual(err.exception.code,401)
                self.assertEqual(backend.locations(db),[tuple(row) for row in locations])
                req=Request(url+'/v1/search?q=C_TEST',headers={'Authorization':'Bearer '+token})
                with urlopen(req) as response:
                    old=json.loads(response.read())
                self.assertEqual(old['api_version'],1)
                self.assertEqual(len(old['rows'][0]),14)
                self.assertEqual(old['rows'][0][6],5)
                self.assertEqual(client.search('not there'),[])
                with self.assertRaises(RuntimeError):
                    backend.RemoteInventory(url,token='wrong').status()
                with self.assertRaises(HTTPError) as err:
                    urlopen(Request(url+'/v1/search',data=b'{}',method='POST'))
                self.assertEqual(err.exception.code,405)
                with self.assertRaises(ValueError):
                    backend.validate_url('http://example.com')
                with self.assertRaises(ValueError):
                    backend.validate_url('http://10.1.2.3')
                self.assertEqual(backend.validate_url('http://10.1.2.3',True),'http://10.1.2.3')
                settings.write_text(json.dumps({'db_path':str(root/'not-a-local-db'),
                            'db_mode':'remote','remote_url':url}),encoding='utf-8')
                app=wx.App(False)
                dlg=ui.SearchDialog(None)
                try:
                    deadline=time.monotonic()+8
                    while '1 lots' not in dlg.info_label.GetLabel() and time.monotonic()<deadline:
                        wx.YieldIfNeeded()
                        time.sleep(.025)
                    self.assertIn('Read only',dlg.info_label.GetLabel())
                    self.assertIn('1 lots',dlg.info_label.GetLabel())
                    self.assertFalse(dlg.import_btn.IsEnabled())
                    self.assertFalse(dlg.scanqr_btn.IsEnabled())
                    dlg.search_ctrl.SetValue('C_TEST')
                    dlg.on_search(None)
                    deadline=time.monotonic()+8
                    while dlg.result_list.GetItemCount()!=1 and time.monotonic()<deadline:
                        wx.YieldIfNeeded()
                        time.sleep(.025)
                    self.assertEqual(dlg.result_list.GetItemCount(),1)
                    self.assertEqual(dlg._row_meta[0]['order_qty'],5)
                    dlg.on_split_quantity(0)
                    dlg.on_edit_location(0)
                    dlg.on_import(None)
                    dlg.on_scan_qr(None)
                    self.assertFalse((root/'not-a-local-db').exists())
                    # No environment token: the real Settings UI must work on its own.
                    os.environ.pop(backend.TOKEN_ENV,None)
                    settings_module=sys.modules[launcher.PACKAGE+'.settings']
                    settings_cls=settings_module.SettingsDialog
                    sd=settings_cls(dlg,dlg.options,dlg.get_database_path())
                    try:
                        self.assertEqual(sd.get_options()['db_mode'],'remote')
                        self.assertFalse(sd.loc_upd_btn.IsEnabled())
                        self.assertTrue(sd.remote_test.IsEnabled())
                        self.assertIn("127.0.0.1:18766",sd.remote_url_ctrl.GetHint())
                        self.assertIn("separate service",sd.remote_url_label.GetToolTip().GetTip())
                        self.assertIn("without /v2/status",sd.remote_url_ctrl.GetToolTip().GetTip())
                        self.assertIn("no automatic local fallback",sd.db_mode_choice.GetToolTip().GetTip())
                        self.assertIn("does not encrypt",sd.remote_http_check.GetToolTip().GetTip())
                        self.assertIn("does not change stock",sd.remote_test.GetToolTip().GetTip())
                        self.assertTrue(sd.remote_token_ctrl.GetWindowStyleFlag() & wx.TE_PASSWORD)
                        self.assertEqual(sd.remote_token_ctrl.GetValue(),'')
                        self.assertIn("Not stored",sd.remote_token_ctrl.GetToolTip().GetTip())
                        self.assertEqual(sd.remote_url_ctrl.GetValue(),url)
                        sd.remote_token_ctrl.SetValue(token)
                        sd._test_remote(None)
                        deadline=time.monotonic()+8
                        while not sd.remote_test.IsEnabled() and time.monotonic()<deadline:
                            wx.YieldIfNeeded()
                            time.sleep(.025)
                        self.assertIn('Connected: 1 lots',sd.remote_status.GetLabel())
                        self.assertIn('read only',sd.loc_note.GetLabel())
                        self.assertEqual(sd.loc_list.GetItemCount(),len(locations))
                        self.assertTrue(sd.loc_list.IsEnabled())
                        self.assertFalse(sd.loc_name_ctrl.IsEditable())
                        self.assertFalse(sd.loc_upd_btn.IsEnabled())
                        sd.on_loc_update(None)
                        sd.on_loc_add(None)
                        sd.on_loc_toggle(None)
                        with patch.object(sd,'EndModal') as close:
                            sd._validate_ok(None)
                            close.assert_called_once_with(wx.ID_OK)
                        self.assertEqual(backend.RemoteInventory(url).status()['total'],1)
                        self.assertEqual(backend.get_session_token('http://127.0.0.1:1'),'')
                        settings_module.save_options(sd.get_options())
                        self.assertNotIn(token,settings.read_text())
                        self.assertNotIn('remote_token',settings_module.load_options())
                        sd.remote_url_ctrl.SetValue('http://127.0.0.1:1')
                        self.assertEqual(sd.remote_token_ctrl.GetValue(),'')
                        self.assertEqual(sd.loc_list.GetItemCount(),0)
                        sd.remote_url_ctrl.SetValue(url)
                        self.assertEqual(backend.get_session_token(url),token)
                        sd.db_mode_choice.SetSelection(0)
                        sd._mode_changed(None)
                        self.assertEqual(sd.get_options()['db_mode'],'local')
                        self.assertFalse(sd.remote_test.IsEnabled())
                        self.assertFalse(sd.cache_btn.IsEnabled())
                        self.assertFalse((root/'not-a-local-db').exists())
                        # Selecting a folder immediately loads its own locations.
                        second=root/'second'
                        second.mkdir()
                        second_db=second/'components.db'
                        importer.ensure_schema(str(second_db))
                        importer.add_location(str(second_db),'ZTEST','Second DB')
                        sd.db_path_ctrl.SetPath(str(second))
                        event=wx.CommandEvent(wx.EVT_DIRPICKER_CHANGED.typeId,sd.db_path_ctrl.GetId())
                        sd.db_path_ctrl.ProcessEvent(event)
                        self.assertEqual(pathlib.Path(sd.db_path),second_db)
                        self.assertTrue(any(row[1]=='ZTEST' for row in sd._loc_rows))
                        evt=wx.ListEvent(wx.EVT_LIST_COL_CLICK.typeId,sd.loc_list.GetId());evt.SetColumn(1)
                        sd.on_loc_sort(evt);sd.on_loc_sort(evt)
                        self.assertEqual(sd._loc_rows[0][1],'ZTEST')
                        self.assertEqual(sd.loc_list.GetItemText(0,1),'ZTEST')
                        sd.loc_list.Select(0);sd.on_loc_select(None)
                        self.assertEqual(sd.loc_uid_ctrl.GetValue(),str(sd._loc_rows[0][0]))

                        self.assertTrue(sd.loc_upd_btn.IsEnabled())
                        sd.db_path_ctrl.SetPath(str(root))
                        sd._local_folder_changed(None)
                        self.assertFalse(any(row[1]=='ZTEST' for row in sd._loc_rows))
                        empty=root/'empty'
                        empty.mkdir()
                        sd.db_path_ctrl.SetPath(str(empty))
                        sd._local_folder_changed(None)
                        self.assertIn('No components.db',sd.local_status.GetLabel())
                        self.assertEqual(sd.loc_list.GetItemCount(),0)
                        self.assertFalse(sd.loc_upd_btn.IsEnabled())
                        self.assertTrue(sd.create_db_btn.IsEnabled())
                        with patch.object(wx,'MessageBox',return_value=wx.NO), patch.object(sd,'EndModal') as close:
                            sd._validate_ok(None)
                            close.assert_not_called()
                        self.assertFalse((empty/'components.db').exists())
                        with patch.object(wx,'MessageBox',return_value=wx.YES):
                            self.assertTrue(sd._create_database(None))
                        self.assertIn('Database found',sd.local_status.GetLabel())
                        self.assertTrue((empty/'components.db').is_file())
                        self.assertGreater(sd.loc_list.GetItemCount(),0)
                        self.assertFalse(sd.create_db_btn.IsEnabled())
                        bad=root/'bad'
                        bad.mkdir()
                        bad_db=bad/'components.db'
                        bad_db.write_bytes(b'not a database')
                        sd.db_path_ctrl.SetPath(str(bad))
                        sd._local_folder_changed(None)
                        self.assertIn('Cannot read',sd.local_status.GetLabel())
                        self.assertFalse(sd.create_db_btn.IsEnabled())
                        with patch.object(wx,'MessageBox'), patch.object(sd,'EndModal') as close:
                            sd._validate_ok(None)
                            close.assert_not_called()
                        self.assertEqual(bad_db.read_bytes(),b'not a database')
                    finally:
                        sd.Destroy()
                finally:
                    dlg.Destroy()
                    wx.YieldIfNeeded()
                    app.Destroy()
                self.assertEqual(db.read_bytes(),source_bytes)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(3)
                backend._session_tokens.clear()
                if original_token is None:
                    os.environ.pop(backend.TOKEN_ENV,None)
                else:
                    os.environ[backend.TOKEN_ENV]=original_token


if __name__=='__main__':
    unittest.main()
