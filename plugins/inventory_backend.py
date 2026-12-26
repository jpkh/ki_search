"""Read-only inventory API v1. Independent of wx and PCB Editor.

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import hmac
import ipaddress
import json
import os
import pathlib
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, parse_qs
from urllib.request import (Request, build_opener, ProxyHandler,
                            HTTPRedirectHandler)

API_VERSION = 1
TOKEN_ENV = 'KI_SEARCH_REMOTE_TOKEN'
ROW_COUNT = 14
MAX_BODY = 8 * 1024 * 1024


def _connect(path):
    return sqlite3.connect(pathlib.Path(path).resolve().as_uri() + '?mode=ro',
                           uri=True, timeout=3)


def status(path):
    with closing(_connect(path)) as conn:
        total = conn.execute('SELECT COUNT(*) FROM components').fetchone()[0]
        last = conn.execute("SELECT value FROM meta WHERE key='last_update'").fetchone()
    return {'api_version': API_VERSION, 'read_only': True,
            'total': total, 'last_update': last[0] if last else None}


def search(path, term):
    if not isinstance(term, str) or not term.strip() or len(term) > 256:
        raise ValueError('Enter a search term of 1-256 characters.')
    val = '%' + term.replace('*', '%').replace('?', '_') + '%'
    # Keep the existing UI row order and add storage-code searching.
    sql = """SELECT c.rowid,c.lcsc_part_number,c.manufacture_part_number,
      c.manufacturer,c.package,c.description,c.order_qty,c.unit_price,
      c.order_price,COALESCE(l.code,c.location),c.location_id,c.import_id,
      i.file_name,COALESCE(i.supplier,c.supplier)
      FROM components c LEFT JOIN imports i ON i.rowid=c.import_id
      LEFT JOIN locations l ON l.id=c.location_id
      WHERE c.lcsc_part_number LIKE ? OR c.manufacture_part_number LIKE ?
      OR c.manufacturer LIKE ? OR c.package LIKE ? OR c.description LIKE ?
      OR CAST(c.order_qty AS TEXT) LIKE ? OR CAST(c.unit_price AS TEXT) LIKE ?
      OR CAST(c.order_price AS TEXT) LIKE ? OR COALESCE(l.code,c.location) LIKE ?
      ORDER BY c.package COLLATE NOCASE,c.lcsc_part_number,c.rowid"""
    with closing(_connect(path)) as conn:
        return conn.execute(sql, [val] * 9).fetchall()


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
        self.token = token if token is not None else os.environ.get(TOKEN_ENV, '')
        if not self.token:
            raise ValueError('Set the {} environment variable before connecting.'.format(TOKEN_ENV))

    def _get(self, path, query=None):
        url = self.url + '/v1/' + path
        if query:
            url += '?' + urlencode(query)
        req = Request(url, headers={'Authorization': 'Bearer ' + self.token,
                                    'Accept': 'application/json'})
        # Never forward credentials through a redirect or an ambient proxy.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(req, timeout=4) as response:
                raw = response.read(MAX_BODY + 1)
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            if isinstance(exc, HTTPError):
                raise RuntimeError('Inventory server returned HTTP {}'.format(exc.code)) from None
            raise RuntimeError('Inventory server unreachable.') from None
        if len(raw) > MAX_BODY:
            raise RuntimeError('Inventory response exceeds the client size limit.')
        obj = json.loads(raw.decode('utf-8'))
        if not isinstance(obj, dict) or obj.get('api_version') != API_VERSION:
            raise RuntimeError('Incompatible inventory API version.')
        return obj

    def status(self):
        obj = self._get('status')
        if type(obj.get('total')) is not int or obj.get('read_only') is not True:
            raise RuntimeError('Unsupported inventory server capability.')
        return obj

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
            payload['api_version'] = API_VERSION
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            if not hmac.compare_digest(self.headers.get('Authorization',''),
                                       'Bearer ' + token):
                self._json(401, {'error':'Unauthorized'})
                return
            parsed = urlsplit(self.path)
            try:
                if parsed.path == '/v1/status':
                    response = status(db_path)
                elif parsed.path == '/v1/search':
                    term = parse_qs(parsed.query).get('q', [''])[0]
                    rows = search(db_path, term)
                    # Preserve purchase row structure; never expose absolute
                    # local source paths, if an old import stored them.
                    rows = [list(row) for row in rows]
                    for row in rows:
                        if row[12]:
                            row[12] = str(row[12]).replace('\\','/').rsplit('/',1)[-1]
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
