"""Read-only inventory API v1. Independent of wx and PCB Editor.

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import base64
import hmac
import ipaddress
import json
import os
import pathlib
import sqlite3
from contextlib import closing, nullcontext
import uuid
from http.server import BaseHTTPRequestHandler
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import (Request, build_opener, ProxyHandler,
                            HTTPRedirectHandler)

from .part_metadata import SUPPLIER_SQL, has_metadata
from .footprint_aliases import has_aliases, aliases_in, read_aliases

API_VERSION = 2
TOKEN_ENV = 'KI_SEARCH_REMOTE_TOKEN'
ROW_COUNT = 18
MAX_BODY = 64 * 1024 * 1024

# In-memory credentials scoped to an exact validated base URL. Never written
# into settings or logged. CLI clients can still provide an environment token.
_session_tokens = {}


def get_session_token(url, allow_private_http=False):
    base = validate_url(url, allow_private_http)
    if base in _session_tokens: return _session_tokens[base]
    if os.environ.get(TOKEN_ENV): return os.environ[TOKEN_ENV]
    from .client_config import load_credential
    return load_credential(base)


def set_session_token(url, allow_private_http, token):
    base = validate_url(url, allow_private_http)
    if token and (not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token)):
        raise ValueError('Enter a valid server token without spaces or control characters.')
    _session_tokens[base] = token



def _connect(path):
    return sqlite3.connect(pathlib.Path(path).resolve().as_uri() + '?mode=ro',
                           uri=True, timeout=3)


def status(path):
    with closing(_connect(path)) as conn:
        total = conn.execute('SELECT COUNT(*) FROM components').fetchone()[0]
        last = conn.execute("SELECT value FROM meta WHERE key='last_update'").fetchone()
    return {'api_version': API_VERSION, 'read_only': True,
            'total': total, 'last_update': last[0] if last else None}


def locations(path):
    """Read-only location list; never call ensure_schema on a snapshot."""
    with closing(_connect(path)) as conn:
        return conn.execute(
            "SELECT id, code, COALESCE(name,''), COALESCE(disabled,0) "
            "FROM locations ORDER BY disabled, id").fetchall()


def search(path, term, connection=None):
    if not isinstance(term, str) or not term.strip() or len(term) > 256:
        raise ValueError('Enter a search term of 1-256 characters.')
    val = '%' + term.replace('*', '%').replace('?', '_') + '%'
    # New metadata is optional on old/read-only databases.
    with (closing(_connect(path)) if connection is None else nullcontext(connection)) as conn:
        has=has_metadata(conn)
        assigned=("CASE WHEN m.footprint_status IN ('standard_package','manual_verified') "
                  "THEN m.footprint ELSE '' END") if has else "''"
        status="COALESCE(m.footprint_status,'')" if has else "''"
        evidence="COALESCE(m.evidence,'')" if has else "''"
        candidate=("CASE WHEN m.footprint_status='review' THEN m.footprint ELSE '' END") if has else "''"
        join=("LEFT JOIN part_metadata m ON m.supplier="+SUPPLIER_SQL+
              " AND m.supplier_part_number=TRIM(COALESCE(c.lcsc_part_number,''))"+
              " AND m.mpn=TRIM(COALESCE(c.manufacture_part_number,''))"+
              " AND m.manufacturer=TRIM(COALESCE(c.manufacturer,''))") if has else ""
        alias_join = (" LEFT JOIN footprint_aliases a ON a.footprint=" + assigned
                      if has and has_aliases(conn) else "")
        alias_expr = "COALESCE(a.alias,'')" if alias_join else "''"
        sql = """SELECT c.rowid,c.lcsc_part_number,c.manufacture_part_number,
          c.manufacturer,c.package,{assigned},c.description,c.order_qty,c.unit_price,
          c.order_price,COALESCE(l.code,c.location),c.location_id,c.import_id,
          i.file_name,{supplier},{status},{evidence},{candidate}
          FROM components c LEFT JOIN imports i ON i.rowid=c.import_id
          LEFT JOIN locations l ON l.id=c.location_id {join} {alias_join}
          WHERE c.lcsc_part_number LIKE ? OR c.manufacture_part_number LIKE ?
          OR c.manufacturer LIKE ? OR c.package LIKE ? OR c.description LIKE ?
          OR CAST(c.order_qty AS TEXT) LIKE ? OR CAST(c.unit_price AS TEXT) LIKE ?
          OR CAST(c.order_price AS TEXT) LIKE ? OR COALESCE(l.code,c.location) LIKE ?
          OR {assigned} LIKE ? OR {alias_expr} LIKE ?
          ORDER BY c.package COLLATE NOCASE,c.lcsc_part_number,c.rowid""".format(
              assigned=assigned,supplier=SUPPLIER_SQL,status=status,
              evidence=evidence,candidate=candidate,join=join,
              alias_join=alias_join,alias_expr=alias_expr)
        return conn.execute(sql, [val] * 11).fetchall()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_url(url, allow_private_http=False):
    url = (url or '').strip().rstrip('/')
    parsed = urlsplit(url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('Enter an inventory API base URL (http:// or https://).')
    if parsed.scheme == 'http':
        host = parsed.hostname.lower()
        allowed = host == 'localhost'
        try:
            ip = ipaddress.ip_address(host)
            allowed = allowed or ip.is_loopback
            if allow_private_http and ip.version == 4:
                allowed = allowed or any(ip in ipaddress.ip_network(net) for net in
                    ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16'))
        except ValueError:
            pass
        if not allowed:
            raise ValueError('Use HTTPS, loopback HTTP, or explicitly enable HTTP on your private tunnel.')
    return url


class RemoteInventory:
    def __init__(self, url, allow_private_http=False, token=None):
        self.url = validate_url(url, allow_private_http)
        self.token = token if token is not None else get_session_token(self.url, allow_private_http)
        if not self.token:
            raise ValueError('Enter the remote API token in Settings before connecting.')
        if not self.token.isascii() or any(not 33 <= ord(c) <= 126 for c in self.token):
            raise ValueError('Enter a valid server token without spaces or control characters.')

    def _get(self, path, query=None):
        return self._request(path,query)

    def _request(self, path, query=None, version=2, body=None):
        url = self.url + '/v{}/'.format(version) + path
        if query:
            url += '?' + urlencode(query)
        req = Request(url, data=json.dumps(body).encode('utf-8') if body is not None else None,
                      headers={'Authorization': 'Bearer ' + self.token,
                               'Accept': 'application/json', 'Content-Type': 'application/json'})
        # Never forward credentials through a redirect or an ambient proxy.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(req, timeout=4) as response:
                raw = response.read(MAX_BODY + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, HTTPError):
                message='Inventory server returned HTTP {}'.format(exc.code)
                if version==3 and exc.code in (400,409):
                    try:
                        detail=json.loads(exc.read(4096)).get('error')
                        if isinstance(detail,str): message+=': '+detail[:400]
                    except Exception: pass
                raise RuntimeError(message) from None
            raise RuntimeError('Inventory server unreachable.') from None
        if len(raw) > MAX_BODY:
            raise RuntimeError('Inventory response exceeds the client size limit.')
        obj = json.loads(raw.decode('utf-8'))
        if not isinstance(obj, dict) or obj.get('api_version') != version:
            raise RuntimeError('Incompatible inventory API version.')
        return obj

    def capabilities(self):
        try: return self._request('capabilities',version=3)
        except RuntimeError as exc:
            if str(exc)=='Inventory server returned HTTP 404':
                return {'writable':False,'actions':[]}
            raise

    def editable_search(self,term):
        caps=self.capabilities()
        if not caps.get('writable'):
            return self.search(term),self.footprint_aliases(),{},[]
        obj=self._request('search',{'q':term},version=3)
        rows=obj.get('rows'); states=obj.get('states'); aliases=obj.get('aliases')
        if (not isinstance(rows,list) or not all(isinstance(r,list) and len(r)==ROW_COUNT for r in rows)
            or not isinstance(states,dict) or not isinstance(aliases,dict)
            or any(str(r[0]) not in states for r in rows)):
            raise RuntimeError('Invalid writable inventory response.')
        return rows,aliases,states,obj.get('known_footprints',[])

    def import_csv(self,path,supplier):
        path=pathlib.Path(path)
        with path.open('rb') as f: raw=f.read(4*1024*1024+1)
        if len(raw)>4*1024*1024: raise ValueError('CSV too large (4 MiB limit).')
        return self.mutate('import.csv',{'file_name':path.name,'supplier':supplier,'content':base64.b64encode(raw).decode('ascii')})

    def qr_candidates(self,pc,pm):
        obj=self._request('qr-candidates',{'pc':pc,'pm':pm},version=3)
        return obj['rows'],obj['states']

    def location_states(self):
        obj=self._request('locations',version=3)
        return obj['locations'],obj['states']

    def mutate(self,action,params, request_id=None):
        # On an uncertain transport result, replay exactly the same request once.
        rid=request_id or str(uuid.uuid4())
        body={'request_id':rid,'action':action,'params':params}
        try: result=self._request('mutate',version=3,body=body)
        except RuntimeError as exc:
            if str(exc) not in ('Inventory server unreachable.','Inventory server returned HTTP 503'):
                raise
            try: result=self._request('mutate',version=3,body=body)
            except Exception:
                raise RuntimeError('Write outcome unconfirmed. Refresh the server data before retrying. Request '+rid) from None
        if result.get('request_id')!=rid:
            raise RuntimeError('Write outcome unconfirmed. Refresh the server data before retrying.')
        return result['result']

    def status(self):
        obj = self._get('status')
        if type(obj.get('total')) is not int or obj.get('read_only') is not True:
            raise RuntimeError('Unsupported inventory server capability.')
        return obj

    def footprint_aliases(self):
        try:
            aliases = self._get('footprint-aliases').get('aliases')
        except RuntimeError as exc:
            # Older API v2 servers can still return their full footprint IDs.
            if str(exc) == 'Inventory server returned HTTP 404':
                return {}
            raise
        if not isinstance(aliases, dict) or not all(isinstance(k,str) and isinstance(v,str)
                                                    for k,v in aliases.items()):
            raise RuntimeError('Invalid remote footprint aliases response.')
        return aliases

    def locations(self):
        rows = self._get('locations').get('locations')
        if not isinstance(rows, list) or not all(
                isinstance(row, list) and len(row) == 4 and
                type(row[0]) is int and isinstance(row[1], str) and
                isinstance(row[2], str) and row[3] in (0, 1)
                for row in rows):
            raise RuntimeError('Invalid remote storage locations response.')
        return rows

    def search(self, term):
        obj = self._get('search', {'q': term})
        rows = obj.get('rows')
        if not isinstance(rows, list) or not all(isinstance(row, list) and
                len(row) == ROW_COUNT for row in rows):
            raise RuntimeError('Invalid inventory response.')
        return rows


def make_handler(db_path, token):
    if not token:
        raise ValueError('Inventory server token is required.')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass  # Do not log search terms or auth.
        def _json(self, code, payload):
            payload['api_version'] = 1 if self.path.startswith('/v1/') else API_VERSION
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            if not hmac.compare_digest(self.headers.get('Authorization','').encode('utf-8'),
                                       ('Bearer ' + token).encode('utf-8')):
                self._json(401, {'error':'Unauthorized'})
                return
            parsed = urlsplit(self.path)
            try:
                if parsed.path in ('/v1/status','/v2/status'):
                    response = status(db_path)
                elif parsed.path == '/v2/footprint-aliases':
                    response = {'aliases': read_aliases(db_path)}
                elif parsed.path == '/v2/locations':
                    response = {'locations': locations(db_path)}
                elif parsed.path in ('/v1/search','/v2/search'):
                    term = parse_qs(parsed.query).get('q', [''])[0]
                    rows = search(db_path, term)
                    # Preserve purchase row structure; never expose absolute
                    # local source paths, if an old import stored them.
                    rows = [list(row) for row in rows]
                    for row in rows:
                        if row[13]:
                            row[13] = str(row[13]).replace('\\','/').rsplit('/',1)[-1]
                    if parsed.path == '/v1/search':
                        rows = [row[:5]+row[6:15] for row in rows]
                    response = {'rows': rows}
                else:
                    self._json(404, {'error':'Unknown endpoint'})
                    return
            except ValueError:
                self._json(400, {'error':'Invalid query'})
                return
            except (sqlite3.Error, OSError):
                self._json(503, {'error':'Database unavailable'})
                return
            self._json(200, response)
        def do_POST(self):
            self._json(405, {'error':'Read-only inventory preview'})
    return Handler
