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
                    settings_cls=sys.modules[launcher.PACKAGE+'.settings'].SettingsDialog
                    sd=settings_cls(dlg,dlg.options,dlg.get_database_path())
                    try:
                        self.assertEqual(sd.get_options()['db_mode'],'remote')
                        self.assertFalse(sd.loc_upd_btn.IsEnabled())
                        self.assertTrue(sd.remote_test.IsEnabled())
                        sd.db_mode_choice.SetSelection(0)
                        sd._mode_changed(None)
                        self.assertEqual(sd.get_options()['db_mode'],'local')
                        self.assertFalse(sd.remote_test.IsEnabled())
                        self.assertFalse((root/'not-a-local-db').exists())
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
                if original_token is None:
                    os.environ.pop(backend.TOKEN_ENV,None)
                else:
                    os.environ[backend.TOKEN_ENV]=original_token


if __name__=='__main__':
    unittest.main()
