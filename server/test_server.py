"""Standalone server tests; stdlib only, synthetic databases, no service install."""
import argparse
import concurrent.futures
import hashlib
import json
import pathlib
import sqlite3
import tempfile
import threading
import unittest
import uuid
from contextlib import closing
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

import inventory_server as srv
import write_api


def fixture(path):
    with closing(sqlite3.connect(path)) as c, c:
        c.executescript("""
        CREATE TABLE components (lcsc_part_number TEXT,manufacture_part_number TEXT,
          manufacturer TEXT,customer_no TEXT,package TEXT,description TEXT,rohs TEXT,
          order_qty INTEGER,min_mult_order_qty TEXT,unit_price REAL,order_price REAL,
          supplier TEXT,import_id INTEGER,schema_version INTEGER,location TEXT,location_id INTEGER);
        CREATE TABLE imports(file_name TEXT PRIMARY KEY,content_hash TEXT,supplier TEXT,imported_at TEXT,
          rows_added INTEGER,currency TEXT,order_key TEXT);
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE locations(id INTEGER PRIMARY KEY AUTOINCREMENT,code TEXT UNIQUE NOT NULL,
          name TEXT DEFAULT '',disabled INTEGER DEFAULT 0);
        INSERT INTO imports VALUES('test.csv','hash','LCSC','test',1,'USD','TEST');
        INSERT INTO meta VALUES('last_update','test');
        INSERT INTO locations(code,name,disabled) VALUES('BU1','Fixture bin',0),('BU2','Other',0),('OLD','Disabled',1);
        INSERT INTO components VALUES('C_TEST','TEST0603','Fixture Maker','','0603',
          '0603 Chip Resistor','yes',11000,'1',0.0009,9.90,'LCSC',1,1,NULL,1);
        """)


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=pathlib.Path(self.temp.name)
        self.source=self.root/'source.db'
        fixture(self.source)
        self.original=self.source.read_bytes()
        self.data=self.root/'data'
        srv.init(argparse.Namespace(source=self.source,data_dir=self.data,bind='127.0.0.1',
                     port=18766,allow_private_http=False,enable_write=True))
        self.db=self.data/'components.db'
        self.read=(self.data/'read-token.txt').read_text()
        self.write=(self.data/'write-token.txt').read_text()
        self.server=srv.Server(('127.0.0.1',0),write_api.make_handler(self.db,self.read,self.write))
        self.thread=threading.Thread(target=self.server.serve_forever)
        self.thread.start()
        self.url='http://127.0.0.1:{}'.format(self.server.server_address[1])
        self.opener=build_opener(ProxyHandler({}))

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join()
        assert self.source.read_bytes()==self.original
        self.temp.cleanup()

    def request(self,path,token=None,body=None):
        headers={'Authorization':'Bearer '+token} if token else {}
        if body is not None: headers['Content-Type']='application/json'
        req=Request(self.url+path,headers=headers,data=json.dumps(body).encode() if body is not None else None)
        with self.opener.open(req,timeout=5) as r:
            return json.loads(r.read())

    def error(self,code,fn):
        with self.assertRaises(HTTPError) as err: fn()
        self.assertEqual(err.exception.code,code)

    def state(self):
        return self.request('/v3/lot-state?id=1',self.read)

    def mutate(self,action,params,rid=None,token=None):
        return self.request('/v3/mutate',token or self.write,
                            {'request_id':rid or str(uuid.uuid4()),'action':action,'params':params})

    def test_tokens_and_permissions(self):
        self.assertNotEqual(self.read,self.write)
        self.error(401,lambda:self.request('/v2/status'))
        self.error(401,lambda:self.request('/v3/capabilities','invalid'))
        self.assertTrue(self.request('/v2/status',self.read)['read_only'])
        self.assertTrue(self.request('/v2/status',self.write)['read_only'])
        self.assertFalse(self.request('/v3/capabilities',self.read)['writable'])
        self.assertTrue(self.request('/v3/capabilities',self.write)['writable'])
        self.error(403,lambda:self.mutate('location.create',{'code':'NO','name':''},token=self.read))
        self.error(405,lambda:self.request('/v2/search',self.write,{}))
        self.error(400,lambda:self.mutate('sql',{'sql':'DROP TABLE components'}))
        self.error(400,lambda:self.mutate('location.create',{'code':'NO','name':'','unexpected':1}))
        self.assertEqual(self.request('/v2/status',self.read)['total'],1)
        self.assertEqual(len(self.request('/v2/locations',self.read)['locations']),3)

    def test_location_idempotency_staleness_alias_and_split(self):
        s=self.state()
        self.error(400,lambda:self.mutate('lot.location',{'rowid':1,'etag':s['etag'],'location_id':3}))
        rid=str(uuid.uuid4())
        params={'rowid':1,'etag':s['etag'],'location_id':2}
        r1=self.mutate('lot.location',params,rid)
        self.assertEqual(r1,self.mutate('lot.location',params,rid))
        self.error(409,lambda:self.mutate('lot.location',{**params,'location_id':1},rid))
        self.error(409,lambda:self.mutate('lot.location',params))
        s=self.state()
        self.mutate('part.footprint',{'rowid':1,'etag':s['etag'],'footprint_etag':s['footprint_etag'],
                    'footprint':'Resistor_SMD:R_0603_1608Metric'})
        self.error(409,lambda:self.mutate('part.footprint',{'rowid':1,'etag':s['etag'],
                    'footprint_etag':s['footprint_etag'],'footprint':''}))
        self.mutate('footprint.alias',{'footprint':'Resistor_SMD:R_0603_1608Metric',
                    'expected_alias':'R_0603','alias':'MyR0603'})
        self.assertEqual(self.request('/v2/footprint-aliases',self.read)['aliases']['Resistor_SMD:R_0603_1608Metric'],'MyR0603')
        self.assertEqual(len(self.request('/v2/search?q=MyR0603',self.read)['rows']),1)
        self.error(409,lambda:self.mutate('footprint.alias',{'footprint':'Resistor_SMD:R_0603_1608Metric',
                    'expected_alias':'R_0603','alias':'Other'}))
        s=self.state();params={'rowid':1,'etag':s['etag'],'new_qty':1000}
        rid=str(uuid.uuid4())
        split=self.mutate('lot.split',params,rid)
        self.assertEqual(split,self.mutate('lot.split',params,rid))
        self.assertEqual(split['result']['remaining']['quantity'],10000)
        self.assertEqual(split['result']['created']['quantity'],1000)
        self.assertIsNone(split['result']['created']['location_id'])
        self.error(409,lambda:self.mutate('lot.split',params))
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT COUNT(*),SUM(order_qty) FROM components").fetchone(),(2,11000))
            self.assertAlmostEqual(c.execute("SELECT SUM(order_price) FROM components").fetchone()[0],9.9)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM imports").fetchone()[0],1)

    def test_concurrent_split_and_location_manager_and_backup(self):
        s=self.state();params={'rowid':1,'etag':s['etag'],'new_qty':1000}
        def attempt(_):
            try: self.mutate('lot.split',params);return 200
            except HTTPError as e:return e.code
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt,range(2))),[200,409])
        loc=self.mutate('location.create',{'code':'NEW','name':'new box'})['result']
        self.error(409,lambda:self.mutate('location.create',{'code':'NEW','name':'duplicate'}))
        current=self.request('/v3/location-state?id='+str(loc['id']),self.read)
        self.assertEqual(dict(loc,api_version=3),current)
        updated=self.mutate('location.update',{'id':loc['id'],'etag':loc['etag'],'code':'NEW2',
                           'name':'newer','disabled':True})['result']
        self.assertTrue(updated['disabled'])
        self.error(409,lambda:self.mutate('location.update',{'id':loc['id'],'etag':loc['etag'],
                            'code':'BAD','name':'bad','disabled':False}))
        backup=self.root/'backup.db'
        self.assertEqual(srv.checked_backup(self.db,backup),2)
        with self.assertRaises(FileExistsError): srv.checked_backup(self.db,backup)
        with closing(sqlite3.connect(backup)) as c:
            self.assertEqual(c.execute("PRAGMA integrity_check").fetchone()[0],'ok')
            self.assertEqual(c.execute("SELECT SUM(order_qty) FROM components").fetchone()[0],11000)

    def test_full_remote_clients_import_receiving_and_conflict(self):
        from _ki_search_runtime.qrscan_core import RemoteScanSession
        c=srv.backend.RemoteInventory(self.url,token=self.write)
        other=srv.backend.RemoteInventory(self.url,token=self.write)
        ro=srv.backend.RemoteInventory(self.url,token=self.read)
        self.assertTrue(c.capabilities()['writable'])
        self.assertFalse(ro.capabilities()['writable'])
        a,aliases,states,known=c.editable_search('*')
        b,_,other_states,_=other.editable_search('*')
        self.assertEqual(a,b);self.assertEqual(states,other_states)
        state=states['1'];uid=state['lot_uid'];self.assertEqual(len(uid),32)
        c.mutate('lot.location',{'rowid':1,'etag':state['etag'],'location_id':2})
        with self.assertRaisesRegex(RuntimeError,'409'):
            other.mutate('lot.location',{'rowid':1,'etag':other_states['1']['etag'],'location_id':1})
        source=self.root/'LCSC__WM999123_test.csv'
        source.write_text('LCSC Part Number,Manufacture Part Number,Manufacturer,Package,Description,Quantity,Unit Price($),Ext.Price($)\nC900001,MPN,Maker,402,75R resistor,200,0.01,2\n',encoding='utf-8')
        raw=source.read_bytes();self.assertEqual(c.import_csv(source,'LCSC')['added'],1)
        self.assertEqual(source.read_bytes(),raw)
        with self.assertRaisesRegex(RuntimeError,'409'):other.import_csv(source,'LCSC')
        dupe=self.root/'LCSC__WM999123_reexport.csv';dupe.write_bytes(raw+b'\n')
        with self.assertRaisesRegex(RuntimeError,'409'):other.import_csv(dupe,'LCSC')
        rows,_,state_map,_=other.editable_search('C900001')
        self.assertEqual(rows[0][4],'0402');self.assertEqual(rows[0][7],200)
        new_id=rows[0][0];new_state=state_map[str(new_id)]
        self.assertIsNone(new_state['location_id']);self.assertNotEqual(new_state['lot_uid'],uid)
        qr=RemoteScanSession(other,1,'BU1',dry_run=True)
        msg,prompt=qr.submit('{pc:C900001,on:WM999123,qty:200}')
        self.assertIsNone(prompt);self.assertIn('DRY-RUN',' '.join(msg))
        qr.set_dry_run(False);msg,prompt=qr.submit('{pc:C900001,on:WM999123,qty:200}')
        self.assertIsNone(prompt);self.assertEqual(qr.counters['updated'],1)
        msg,_=qr.submit('{pc:C900001,on:WM999123,qty:200}')
        self.assertEqual(qr.counters['already'],1)
        rows,_,states,_=other.editable_search('C900001');state=states[str(new_id)]
        other.mutate('lot.split',{'rowid':new_id,'etag':state['etag'],'new_qty':100})
        qr.set_location(2,'BU2');msgs,prompt=qr.submit('{pc:C900001,on:WM999123,qty:100}')
        self.assertIsNotNone(prompt);self.assertEqual(qr.counters['updated'],1)
        qr.submit('n');self.assertEqual(qr.counters['updated'],1)
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*),COUNT(DISTINCT lot_uid),SUM(order_qty) FROM components').fetchone(),(3,3,11200))
            self.assertEqual(conn.execute('SELECT content FROM inventory_import_files').fetchone()[0],raw)
            self.assertEqual(conn.execute('SELECT lot_uid FROM components WHERE rowid=1').fetchone()[0],uid)
        backup=self.root/'full-backup.db';srv.checked_backup(self.db,backup)
        with closing(sqlite3.connect(backup)) as conn:
            self.assertEqual(conn.execute('SELECT content FROM inventory_import_files').fetchone()[0],raw)
            self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0],'ok')

    def test_read_only_default_and_no_public_bind(self):
        for addr in ('0.0.0.0','8.8.8.8','10.10.0.1'):
            with self.assertRaises(ValueError): srv.validate_bind(addr,False)
        self.assertEqual(srv.validate_bind('10.10.0.1',True),'10.10.0.1')
        with self.assertRaises(ValueError): srv.validate_bind('0.0.0.0',True)
        ro=self.root/'readonly'
        srv.init(argparse.Namespace(source=self.source,data_dir=ro,bind='127.0.0.1',port=18766,
                      allow_private_http=False,enable_write=False))
        self.assertFalse((ro/'write-token.txt').exists())
        self.assertTrue((ro/'read-token.txt').exists())

if __name__=="__main__":
    unittest.main()
