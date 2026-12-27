"""Regression: real wx client, disconnected startup, revision checks and reconnect."""
import argparse, importlib, importlib.util, json, pathlib, sys, tempfile, threading, time, unittest
from unittest.mock import patch
import wx
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'server'))
import inventory_server as srv
import write_api
from test_server import fixture
spec=importlib.util.spec_from_file_location('offline_launcher',ROOT/'tools'/'ki-search.py')
launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)


class OfflineCacheTest(unittest.TestCase):
    def test_disconnect_reconnect_and_revision(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); source=root/'source.db';fixture(source);original=source.read_bytes()
            data=root/'server'
            srv.init(argparse.Namespace(source=source,data_dir=data,bind='127.0.0.1',port=18766,allow_private_http=False,enable_write=True))
            target=data/'components.db';token=(data/'write-token.txt').read_text();read=(data/'read-token.txt').read_text()
            handler=write_api.make_handler(target,read,token)
            server=srv.Server(('127.0.0.1',0),handler);port=server.server_address[1]
            worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
            url='http://127.0.0.1:'+str(port);settings=root/'settings.json'
            settings.write_text(json.dumps({'db_mode':'remote','remote_url':url,'db_path':str(root/'forbidden-local')}))
            ui=launcher.load_ui(settings)
            api=importlib.import_module(launcher.PACKAGE+'.inventory_backend')
            cache=importlib.import_module(launcher.PACKAGE+'.offline_cache')
            cfg=importlib.import_module(launcher.PACKAGE+'.client_config')
            api.set_session_token(url,False,token)
            app=wx.App(False);dlg=None
            def wait(pred):
                until=time.monotonic()+10
                while time.monotonic()<until and not pred():wx.YieldIfNeeded();time.sleep(.02)
                self.assertTrue(pred(),'Timed out waiting for GUI result')
            def stop():
                nonlocal server,worker
                if server:
                    server.shutdown();server.server_close();worker.join();server=None
            try:
                with patch.object(cfg,'config_dir',return_value=root/'private-config'):
                    client=api.RemoteInventory(url)
                    a=client._request('snapshot',version=3)
                    self.assertIn('rows',a)
                    b=client._request('snapshot',{'revision':a['revision']},version=3)
                    self.assertEqual(set(b),{'api_version','unchanged','revision'})
                    self.assertTrue(b['unchanged'])
                    ro=api.RemoteInventory(url,token=read)._request('snapshot',version=3)
                    self.assertEqual(ro['states'],{})
                    self.assertEqual(ro['rows'],a['rows'])
                    dlg=ui.SearchDialog(None)
                    wait(lambda:dlg._remote_writable and not dlg._cache_busy)
                    path=cache.cache_path(url);self.assertEqual(path.parent.name,'cache')
                    private=path.read_bytes()
                    self.assertNotIn(token.encode(),private)
                    self.assertNotIn(b'"states"',private)
                    self.assertNotIn(b'"etag"',private)
                    dlg.search_ctrl.SetValue('C_TEST');dlg.on_search(None)
                    self.assertEqual(dlg.result_list.GetItemCount(),1)
                    self.assertTrue(dlg._can_remote_edit(0))
                    self.assertFalse(hasattr(dlg,'cache_btn'))
                    settings_dialog=ui.SettingsDialog(dlg,dlg.options,dlg.get_database_path())
                    try:
                        wait(lambda:settings_dialog.remote_test.IsEnabled())
                        self.assertTrue(settings_dialog.cache_btn.IsEnabled())
                        evt=wx.CommandEvent(wx.EVT_BUTTON.typeId,settings_dialog.cache_btn.GetId())
                        settings_dialog.cache_btn.ProcessEvent(evt)
                        wait(lambda:settings_dialog.cache_btn.IsEnabled() and 'Offline copy verified:' in settings_dialog.remote_status.GetLabel())
                        self.assertTrue(settings_dialog.cache_refresh_requested)
                        self.assertTrue(settings_dialog._remote_editable)
                    finally:settings_dialog.Destroy()
                    dlg._refresh_info();wait(lambda:not dlg._cache_busy)
                    self.assertEqual(path.read_bytes(),private)
                    # Current deployed v3 server does not yet advertise conditional snapshots.
                    original_caps=api.RemoteInventory.capabilities
                    def old_caps(self):
                        caps=original_caps(self);caps.pop('snapshot_revision',None);return caps
                    with patch.object(api.RemoteInventory,'capabilities',old_caps):
                        legacy=cache.refresh(url)
                        self.assertTrue(legacy[4]);self.assertEqual(legacy[0]['rows'],a['rows'])
                        self.assertEqual(path.read_bytes(),private)
                    # Observe a genuine write from another client after manual refresh.
                    state=client.editable_search('C_TEST')[2]['1']
                    client.mutate('lot.location',{'rowid':1,'etag':state['etag'],'location_id':2})
                    dlg._refresh_info();wait(lambda:not dlg._cache_busy and dlg._row_meta[0]['location_id']==2)
                    self.assertNotEqual(path.read_bytes(),private)
                    latest=path.read_bytes()
                    stop()
                    dlg._poll_cache(None);wait(lambda:not dlg._cache_busy and not dlg._cache_online)
                    self.assertIn('OFFLINE / READ ONLY',dlg.info_label.GetLabel())
                    self.assertFalse(dlg.import_btn.IsEnabled());self.assertFalse(dlg.scanqr_btn.IsEnabled())
                    self.assertFalse(dlg._can_remote_edit(0));self.assertEqual(dlg._remote_states,{})
                    dlg.on_import(None);dlg.on_scan_qr(None);dlg.on_split_quantity(0);dlg.on_edit_location(0);dlg.on_edit_footprint(0)
                    self.assertEqual(path.read_bytes(),latest)
                    dlg.Destroy();wx.YieldIfNeeded();dlg=ui.SearchDialog(None)
                    wait(lambda:dlg._cache_snapshot is not None and not dlg._cache_busy)
                    dlg.search_ctrl.SetValue('C_TEST');dlg.on_search(None)
                    self.assertEqual(dlg._row_meta[0]['location_id'],2)
                    self.assertFalse(dlg._can_remote_edit(0))
                    settings_dialog=ui.SettingsDialog(dlg,dlg.options,dlg.get_database_path())
                    try:
                        wait(lambda:settings_dialog.cache_btn.IsEnabled())
                        evt=wx.CommandEvent(wx.EVT_BUTTON.typeId,settings_dialog.cache_btn.GetId())
                        settings_dialog.cache_btn.ProcessEvent(evt)
                        wait(lambda:settings_dialog.cache_btn.IsEnabled() and 'OFFLINE / READ ONLY' in settings_dialog.remote_status.GetLabel())
                        self.assertFalse(settings_dialog._remote_editable)
                    finally:settings_dialog.Destroy()
                    # Same cached inventory can drive BOM; stale local file never used.
                    offline=cache.refresh(url)
                    self.assertEqual(offline[0]['rows'],dlg._cache_snapshot['rows'])
                    self.assertFalse(offline[4]);self.assertEqual(offline[2],{})
                    api.set_session_token(url,False,'')
                    no_token=cache.refresh(url)
                    self.assertFalse(no_token[4]);self.assertIn('Enter token',no_token[5])
                    api.set_session_token(url,False,token)
                    self.assertIsNone(cache.load('http://127.0.0.1:1'))
                    # Restart server and allow actual timer event to reconnect.
                    server=srv.Server(('127.0.0.1',port),handler)
                    worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
                    client=api.RemoteInventory(url)
                    state=client.editable_search('C_TEST')[2]['1']
                    client.mutate('lot.location',{'rowid':1,'etag':state['etag'],'location_id':1})
                    self.assertEqual(dlg._cache_timer.GetInterval(),30000)
                    dlg._cache_timer.Start(250)
                    deadline=time.monotonic()+8
                    observed=[]
                    def check():
                        if dlg._cache_online and dlg._row_meta[0]['location_id']==1 and not dlg._cache_busy:
                            observed.append(True);dlg.EndModal(wx.ID_OK)
                        elif time.monotonic()>deadline:
                            dlg.EndModal(wx.ID_CANCEL)
                        else:wx.CallLater(50,check)
                    wx.CallLater(50,check)
                    dlg.ShowModal()
                    dlg._cache_timer.Stop()
                    self.assertTrue(observed,dlg.info_label.GetLabel())
                    self.assertTrue(dlg._can_remote_edit(0))
                    api.set_session_token(url,False,'wrong')
                    with self.assertRaisesRegex(RuntimeError,'HTTP 401'):
                        cache.refresh(url)
                    api.set_session_token(url,False,token)
                    stop()
                    path.write_bytes(b'corrupted')
                    with self.assertRaisesRegex(RuntimeError,'no offline cache'):
                        cache.refresh(url)
                    self.assertFalse((root/'forbidden-local').exists())
                    self.assertEqual(source.read_bytes(),original)
            finally:
                if dlg:dlg.Destroy()
                wx.YieldIfNeeded()
                stop()


if __name__=='__main__':unittest.main()
