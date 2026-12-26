#!/usr/bin/env python3
"""Development inventory server: read-only, loopback by default."""
import argparse
import importlib
import sys
import types
import os
import pathlib
from http.server import ThreadingHTTPServer

root = pathlib.Path(__file__).resolve().parents[1]
package=types.ModuleType('_ki_search_inventory_api')
package.__path__=[str(root/'plugins')]
sys.modules[package.__name__]=package
backend=importlib.import_module(package.__name__+'.inventory_backend')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=pathlib.Path, required=True)
    parser.add_argument('--port', type=int, default=18766)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error('Database file does not exist.')
    token = os.environ.get(backend.TOKEN_ENV, '')
    if not token:
        parser.error('Set {} first.'.format(backend.TOKEN_ENV))
    backend.status(args.db)
    with ThreadingHTTPServer(('127.0.0.1', args.port),
                             backend.make_handler(args.db, token)) as httpd:
        print('Read-only inventory API on 127.0.0.1:{}'.format(args.port), flush=True)
        httpd.serve_forever()


if __name__ == '__main__':
    main()
