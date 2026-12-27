"""Explicit transactional API for staged inventory mutations (not yet a full remote client).
No arbitrary SQL, imports, deletion, stock-consumption accounting, or silent retries.
"""
import base64
import hashlib
import hmac
import json
import math
import sqlite3
import uuid
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from urllib.parse import urlsplit, parse_qs

from _ki_search_runtime import inventory_backend as read_api
from _ki_search_runtime import part_metadata as metadata
from _ki_search_runtime import footprint_aliases, csv_ingest, qrscan_core

ACTIONS = ("lot.location", "lot.split", "location.create", "location.update",
           "footprint.alias", "part.footprint", "import.csv")
MAX_REQUEST = 6 * 1024 * 1024


class Conflict(ValueError):
    pass


def digest(obj):
    return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),
                                     ensure_ascii=False).encode()).hexdigest()


def init_write_schema(conn):
    if 'lot_uid' not in {r[1] for r in conn.execute('PRAGMA table_info(components)')}:
        conn.execute('ALTER TABLE components ADD COLUMN lot_uid TEXT')
    conn.execute("UPDATE components SET lot_uid=lower(hex(randomblob(16))) WHERE lot_uid IS NULL")
    conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS inventory_lot_uid ON components(lot_uid)')
    conn.execute("CREATE TRIGGER IF NOT EXISTS inventory_lot_uid_insert AFTER INSERT ON components WHEN NEW.lot_uid IS NULL BEGIN UPDATE components SET lot_uid=lower(hex(randomblob(16))) WHERE rowid=NEW.rowid; END")
    conn.execute('CREATE TABLE IF NOT EXISTS inventory_import_files (import_id INTEGER PRIMARY KEY, content BLOB NOT NULL)')
    conn.execute("CREATE TABLE IF NOT EXISTS inventory_requests ("
                 "request_id TEXT PRIMARY KEY, digest TEXT NOT NULL, "
                 "response TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)")


def get_lot(conn,rowid):
    row=conn.execute("SELECT rowid,* FROM components WHERE rowid=?",(rowid,)).fetchone()
    if row is None:
        raise Conflict("Lot not found. Search again.")
    # Return only opaque revision and required fields. Do not expose source paths.
    ident=conn.execute("SELECT "+metadata.SUPPLIER_SQL+""", c.lcsc_part_number,
        c.manufacture_part_number,c.manufacturer FROM components c
        LEFT JOIN imports i ON i.rowid=c.import_id WHERE c.rowid=?""",(rowid,)).fetchone()
    ident=metadata.identity(*ident)
    part=conn.execute("SELECT footprint, footprint_status, evidence, updated_at FROM part_metadata "
                      "WHERE supplier=? AND supplier_part_number=? AND mpn=? AND manufacturer=?",ident).fetchone()
    return {"rowid":rowid,"etag":digest(list(row)),"identity":list(ident),"footprint_etag":digest([ident,list(part) if part else None])}


def lot_state(conn,rowid):
    # Derive quantity by named column, independently of schema column order.
    result=get_lot(conn,rowid)
    qty=conn.execute("SELECT order_qty,location_id,lot_uid FROM components WHERE rowid=?",(rowid,)).fetchone()
    result.update(quantity=qty[0], location_id=qty[1],lot_uid=qty[2])
    return result


def location_state(conn,location_id):
    row=conn.execute("SELECT id,code,COALESCE(name,''),COALESCE(disabled,0) FROM locations WHERE id=?",
                     (location_id,)).fetchone()
    if not row:
        raise Conflict("Storage location no longer exists.")
    return {"id":row[0],"code":row[1],"name":row[2],"disabled":bool(row[3]),"etag":digest(list(row))}


def integer(value, label,minimum=1):
    if type(value) is not int or value<minimum or value>9223372036854775807:
        raise ValueError("Invalid "+label+".")
    return value


def text(value,label,max_length,blank=False):
    if not isinstance(value,str):
        raise ValueError("Invalid "+label+".")
    value=value.strip()
    if (not value and not blank) or len(value)>max_length or any(ord(c)<32 or ord(c)==127 for c in value):
        raise ValueError("Invalid "+label+".")
    return value


def expect_keys(obj,keys):
    if not isinstance(obj,dict) or set(obj)!=set(keys):
        raise ValueError("Unexpected action parameters.")


def expect_etag(actual,value):
    if not isinstance(value,str) or not hmac.compare_digest(actual,value):
        raise Conflict("Record changed. Refresh and retry with a new request ID.")


def split(conn,rowid,new_qty):
    row=conn.execute("SELECT order_qty,order_price FROM components WHERE rowid=?",(rowid,)).fetchone()
    qty,total=row
    if type(qty) is not int or not 0<new_qty<qty:
        raise ValueError("New lot quantity must be smaller than the current lot.")
    if total is None:
        new_total=remaining_total=None
    else:
        amount=Decimal(str(total))
        if not amount.is_finite() or amount<0:
            raise ValueError("Invalid stored total price; repair before splitting.")
        exact=amount*Decimal(new_qty)/Decimal(qty)
        quantum=Decimal(1).scaleb(min(-4,amount.as_tuple().exponent))
        allocated=exact.quantize(quantum,rounding=ROUND_HALF_UP)
        if amount and (not allocated or allocated==amount):
            allocated=exact
        new_total=float(allocated);remaining_total=float(amount-allocated)
        if not math.isfinite(new_total) or not math.isfinite(remaining_total):
            raise ValueError("Invalid split price.")
    created=conn.execute("""INSERT INTO components
       (lcsc_part_number,manufacture_part_number,manufacturer,customer_no,package,description,
        rohs,order_qty,min_mult_order_qty,unit_price,order_price,supplier,import_id,
        schema_version,location,location_id)
       SELECT lcsc_part_number,manufacture_part_number,manufacturer,customer_no,package,description,
        rohs,?,min_mult_order_qty,unit_price,?,supplier,import_id,schema_version,NULL,NULL
        FROM components WHERE rowid=?""",(new_qty,new_total,rowid))
    if created.rowcount!=1:
        raise Conflict("Could not create lot.")
    conn.execute("UPDATE components SET order_qty=?,order_price=? WHERE rowid=?",
                 (qty-new_qty,remaining_total,rowid))
    return {"remaining":lot_state(conn,rowid),"created":lot_state(conn,created.lastrowid)}


def perform(conn,action,p):
    if action=='import.csv':
        expect_keys(p,('file_name','supplier','content'))
        filename=text(p['file_name'],'file name',255)
        supplier=text(p['supplier'],'supplier',8)
        raw=base64.b64decode(p['content'],validate=True)
        if not 0<len(raw)<=4*1024*1024: raise ValueError('CSV too large or empty.')
        try: result=csv_ingest.ingest(conn,filename,raw,supplier)
        except RuntimeError as exc: raise Conflict(str(exc)) from None
        if not result['added']: raise ValueError('No valid rows to import.')
        import_id=conn.execute('SELECT rowid FROM imports WHERE file_name=?',(filename,)).fetchone()[0]
        conn.execute('INSERT INTO inventory_import_files VALUES (?,?)',(import_id,raw))
        return result
    if action=="lot.location":
        expect_keys(p,("rowid","etag","location_id"))
        rowid=integer(p["rowid"],"lot ID")
        expect_etag(lot_state(conn,rowid)["etag"],p["etag"])
        loc=p["location_id"]
        if loc is not None:
            loc=integer(loc,"location ID")
            if location_state(conn,loc)["disabled"]:
                raise ValueError("Cannot assign a disabled location.")
        conn.execute("UPDATE components SET location_id=?,location=NULL WHERE rowid=?",(loc,rowid))
        return lot_state(conn,rowid)
    if action=="lot.split":
        expect_keys(p,("rowid","etag","new_qty"))
        rowid=integer(p["rowid"],"lot ID")
        expect_etag(lot_state(conn,rowid)["etag"],p["etag"])
        return split(conn,rowid,integer(p["new_qty"],"new quantity"))
    if action=="location.create":
        expect_keys(p,("code","name"))
        code=text(p["code"],"location code",32);name=text(p["name"],"location name",128,True)
        loc=conn.execute("INSERT INTO locations(code,name,disabled) VALUES (?,?,0)",(code,name)).lastrowid
        return location_state(conn,loc)
    if action=="location.update":
        expect_keys(p,("id","etag","code","name","disabled"))
        loc=integer(p["id"],"location ID");expect_etag(location_state(conn,loc)["etag"],p["etag"])
        code=text(p["code"],"location code",32);name=text(p["name"],"location name",128,True)
        if type(p["disabled"]) is not bool:
            raise ValueError("Invalid disabled flag.")
        conn.execute("UPDATE locations SET code=?,name=?,disabled=? WHERE id=?",(code,name,int(p["disabled"]),loc))
        return location_state(conn,loc)
    if action=="footprint.alias":
        expect_keys(p,("footprint","expected_alias","alias"))
        fp=metadata.validate_footprint(text(p["footprint"],"footprint",240))
        expected=text(p["expected_alias"],"previous alias",64,True)
        alias=text(p["alias"],"short name",64,True)
        previous=footprint_aliases.aliases_in(conn).get(fp,"")
        if expected!=previous:
            raise Conflict("Alias changed since last read.")
        conn.execute("INSERT INTO footprint_aliases (footprint,alias) VALUES (?,?) "
                     "ON CONFLICT(footprint) DO UPDATE SET alias=excluded.alias",(fp,alias))
        return {"footprint":fp,"alias":alias}
    if action=="part.footprint":
        expect_keys(p,("rowid","etag","footprint_etag","footprint"))
        rowid=integer(p["rowid"],"lot ID");state=lot_state(conn,rowid)
        expect_etag(state["etag"],p["etag"]);expect_etag(state["footprint_etag"],p["footprint_etag"])
        fp=metadata.validate_footprint(text(p["footprint"],"footprint",240,True))
        metadata._insert(conn,tuple(state["identity"]),fp,"manual_verified" if fp else "review",
                         "User verified assignment" if fp else "User cleared assignment",overwrite=True)
        return lot_state(conn,rowid)
    raise ValueError("Unsupported write action.")


def mutation(db,body):
    expect_keys(body,("request_id","action","params"))
    rid=body["request_id"]
    try: rid=str(uuid.UUID(rid))
    except (ValueError,TypeError,AttributeError): raise ValueError("Use a UUID request ID.") from None
    action=body["action"]
    if action not in ACTIONS:
        raise ValueError("Unsupported write action.")
    fingerprint=digest({"action":action,"params":body["params"]})
    # One writer transaction includes both mutation and idempotency record.
    with closing(sqlite3.connect(db,timeout=5)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        stored=conn.execute("SELECT digest,response FROM inventory_requests WHERE request_id=?",(rid,)).fetchone()
        if stored:
            if stored[0]!=fingerprint:
                raise Conflict("Request ID reused with different data.")
            return json.loads(stored[1])
        result=perform(conn,action,body["params"])
        response={"api_version":3,"request_id":rid,"result":result}
        conn.execute("INSERT INTO inventory_requests(request_id,digest,response) VALUES (?,?,?)",
                     (rid,fingerprint,json.dumps(response,separators=(',',':'))))
        conn.commit()
        return response


def make_handler(db,read_token,write_token=None):
    if not read_token or (write_token is not None and (not write_token or write_token==read_token)):
        raise ValueError("Distinct nonempty tokens required.")
    Base=read_api.make_handler(db,read_token)
    class Handler(Base):
        def authorized(self,token):
            return bool(token) and hmac.compare_digest(
                self.headers.get("Authorization","").encode("utf-8"),
                ("Bearer "+token).encode("utf-8"))
        def reply(self,code,body):
            body=dict(body);body['api_version']=3
            data=json.dumps(body,ensure_ascii=False).encode('utf-8')
            self.send_response(code);self.send_header("Content-Type","application/json; charset=utf-8")
            self.send_header("Cache-Control","no-store");self.send_header("Content-Length",str(len(data)))
            self.end_headers();self.wfile.write(data)
        def do_GET(self):
            if not (self.authorized(read_token) or self.authorized(write_token)):
                if self.path.startswith('/v3/'):
                    self.reply(401,{"error":"Unauthorized"})
                else:
                    self._json(401,{"error":"Unauthorized"})
                return
            parsed=urlsplit(self.path)
            if not parsed.path.startswith('/v3/'):
                # Keep the original API protocol (v2 is read-only for current clients).
                self.headers.replace_header("Authorization","Bearer "+read_token)
                return super().do_GET()
            try:
                if parsed.path=="/v3/capabilities":
                    self.reply(200,{"writable":self.authorized(write_token),
                                    "actions":list(ACTIONS) if self.authorized(write_token) else [],
                                    "status":"staged","import_and_qr_write":True,"snapshot_revision":True})
                    return
                if parsed.path in ("/v3/search","/v3/snapshot"):
                    snapshot=parsed.path=="/v3/snapshot"
                    writable=self.authorized(write_token)
                    if not snapshot and not writable:
                        self.reply(403,{"error":"Write access required"});return
                    query=parse_qs(parsed.query)
                    term='*' if snapshot else query.get('q',[''])[0]
                    with closing(read_api._connect(db)) as conn:
                        conn.execute('BEGIN')
                        rows=[list(r) for r in read_api.search(db,term,connection=conn)]
                        states={str(r[0]):lot_state(conn,r[0]) for r in rows} if writable else {}
                        aliases=footprint_aliases.aliases_in(conn)
                        known=[r[0] for r in conn.execute("SELECT footprint FROM part_metadata WHERE footprint_status IN ('standard_package','manual_verified') AND footprint<>'' GROUP BY footprint ORDER BY count(*) DESC,footprint")] if writable else []
                        for row in rows:
                            if row[13]: row[13]=str(row[13]).replace(chr(92),'/').rsplit('/',1)[-1]
                    body={'rows':rows,'states':states,'aliases':aliases,'known_footprints':known}
                    if snapshot:
                        rev=digest([rows,aliases,states,known])
                        if query.get('revision',[''])[0]==rev:
                            self.reply(200,{'unchanged':True,'revision':rev});return
                        body['revision']=rev
                    self.reply(200,body)
                    return
                if parsed.path=="/v3/qr-candidates":
                    if not self.authorized(write_token):
                        self.reply(403,{"error":"Write access required"});return
                    query=parse_qs(parsed.query)
                    pc=query.get('pc',[''])[0];pm=query.get('pm',[''])[0]
                    if not (pc or pm) or max(len(pc),len(pm))>256: raise ValueError('Invalid QR query')
                    with closing(read_api._connect(db)) as conn:
                        conn.execute('BEGIN')
                        rows=[list(r) for r in qrscan_core.find_candidates(conn,pc,pm) if conn.execute("SELECT "+metadata.SUPPLIER_SQL+" FROM components c LEFT JOIN imports i ON i.rowid=c.import_id WHERE c.rowid=?",(r[0],)).fetchone()[0] in ('LC','LCSC')]
                        for row in rows:
                            if row[4]: row[4]=str(row[4]).replace(chr(92),'/').rsplit('/',1)[-1]
                        states={str(r[0]):lot_state(conn,r[0]) for r in rows}
                    self.reply(200,{'rows':rows,'states':states});return
                if parsed.path=="/v3/locations":
                    if not self.authorized(write_token):
                        self.reply(403,{"error":"Write access required"});return
                    with closing(read_api._connect(db)) as conn:
                        conn.execute('BEGIN')
                        rows=conn.execute("SELECT id,code,COALESCE(name,''),COALESCE(disabled,0) FROM locations ORDER BY disabled,id").fetchall()
                        states={str(r[0]):location_state(conn,r[0]) for r in rows}
                    self.reply(200,{'locations':rows,'states':states});return
                query=parse_qs(parsed.query)
                if set(query)!={"id"} or len(query["id"])!=1:
                    raise ValueError("Expected id.")
                ident=integer(int(query["id"][0]),"ID")
                if not write_token: self.reply(403,{"error":"Write access not enabled"});return
                with closing(read_api._connect(db)) as conn:
                    if parsed.path=="/v3/lot-state": result=lot_state(conn,ident)
                    elif parsed.path=="/v3/location-state": result=location_state(conn,ident)
                    else: self.reply(404,{"error":"Unknown endpoint"});return
                self.reply(200,result)
            except Conflict as exc: self.reply(409,{"error":str(exc)})
            except (ValueError,TypeError): self.reply(400,{"error":"Invalid query"})
            except sqlite3.Error: self.reply(503,{"error":"Database unavailable"})
        def do_POST(self):
            if urlsplit(self.path).path!="/v3/mutate":
                return super().do_POST()
            if not (self.authorized(write_token) or self.authorized(read_token)):
                self.reply(401,{"error":"Unauthorized"});return
            if not self.authorized(write_token):
                self.reply(403,{"error":"Write access not enabled or authorized"});return
            if self.headers.get_content_type()!="application/json" or self.headers.get("Transfer-Encoding"):
                self.reply(415,{"error":"Expected bounded JSON request"});return
            try:
                n=int(self.headers.get("Content-Length","0"))
                if not 0<n<=MAX_REQUEST:
                    self.reply(413,{"error":"Request size out of bounds"});return
                raw=self.rfile.read(n)
                if len(raw)!=n:
                    raise ValueError("Incomplete request.")
                body=json.loads(raw)
                self.reply(200,mutation(db,body))
            except Conflict as exc: self.reply(409,{"error":str(exc)})
            except (ValueError,TypeError,KeyError,OverflowError,UnicodeError): self.reply(400,{"error":"Invalid write request"})
            except sqlite3.IntegrityError: self.reply(409,{"error":"Record conflict"})
            except (sqlite3.Error,OSError): self.reply(503,{"error":"Database unavailable"})
    return Handler
