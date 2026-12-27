#!/usr/bin/env python3
"""Portable, private network inventory server and explicit snapshot installer."""
import argparse
from contextlib import closing
import hashlib
from http.server import ThreadingHTTPServer
import importlib
import ipaddress
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import sys
import threading
import types

HERE=Path(__file__).resolve().parent
runtime=HERE/'runtime'
if not runtime.is_dir():
    runtime=HERE.parent/'plugins'
package=types.ModuleType('_ki_search_runtime')
package.__path__=[str(runtime)]
sys.modules[package.__name__]=package
from _ki_search_runtime import inventory_backend as backend
from _ki_search_runtime import part_metadata, footprint_aliases
import write_api

VERSION="preview-1"
REQUIRED={"components","imports","meta","locations"}


def validate_bind(bind,allow_private):
    ip=ipaddress.ip_address(bind)
    if ip.version!=4 or not (ip.is_loopback or (allow_private and any(
        ip in ipaddress.ip_network(n) for n in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')))):
        raise ValueError("Bind only to IPv4 loopback or an explicitly approved private IPv4 interface. No wildcard or public bind.")
    return str(ip)


def require_schema(conn,write=False):
    tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not REQUIRED<=tables:
        raise ValueError("Open and migrate the source DB in KI-Search first; missing required tables.")
    required={"lcsc_part_number","manufacture_part_number","manufacturer","customer_no","package",
              "description","rohs","order_qty","min_mult_order_qty","unit_price","order_price",
              "supplier","import_id","schema_version","location","location_id"}
    if not required<={r[1] for r in conn.execute("PRAGMA table_info(components)")}:
        raise ValueError("Source database schema needs migration in KI-Search.")
    if write and not {"inventory_requests","part_metadata","footprint_aliases","inventory_import_files"}<=tables:
        raise ValueError("Write schema not initialized; create a fresh staging copy with --enable-write.")


def checked_backup(source,dest):
    if not source.is_file():
        raise ValueError("Source database not found.")
    if source.resolve()==dest.resolve():
        raise ValueError("Choose a separate backup path.")
    # Reserve with exclusive creation, never overwrite a database or backup.
    with dest.open('xb'):
        pass
    with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True,timeout=5)) as src, \
         closing(sqlite3.connect(dest)) as out:
        src.backup(out)
        if out.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("Snapshot integrity check failed.")
        require_schema(out)
        count=out.execute("SELECT COUNT(*) FROM components").fetchone()[0]
    return count


def private_write(path, text):
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'w',encoding='utf-8') as f:f.write(text)


def init(args):
    bind=validate_bind(args.bind,args.allow_private_http)
    if not 1<=args.port<=65535:
        raise ValueError("Invalid port.")
    data=args.data_dir.resolve()
    if data.exists():
        raise ValueError("Installation data directory already exists; choose a fresh directory.")
    data.mkdir(mode=0o700,parents=True,exist_ok=False)
    db=data/'components.db'
    count=checked_backup(args.source.resolve(),db)
    with closing(sqlite3.connect(db)) as conn:
        before=part_metadata.state_digest(conn)
        conn.execute("BEGIN IMMEDIATE")
        part_metadata.ensure_part_metadata(conn)
        footprint_aliases.ensure_aliases(conn)
        assert before==part_metadata.state_digest(conn)
        if args.enable_write: write_api.init_write_schema(conn)
        conn.commit()
        require_schema(conn,args.enable_write)
    if os.name!="nt": os.chmod(db,0o600)
    private_write(data/'read-token.txt',secrets.token_urlsafe(32))
    if args.enable_write: private_write(data/'write-token.txt',secrets.token_urlsafe(32))
    private_write(data/'config.json',json.dumps({"bind":bind,"port":args.port,
        "allow_private_http":bool(args.allow_private_http),"enable_write":bool(args.enable_write),
        "version":VERSION},indent=2)+'\n')
    print("Initialized separate snapshot with {} lots. Token files: {} (read{})".format(
        count,data, " and write" if args.enable_write else ""))
    print("No changes to source database. Keep generated token files private.")


class Server(ThreadingHTTPServer):
    daemon_threads=False
    def get_request(self):
        sock,addr=super().get_request();sock.settimeout(10);return sock,addr


def prepare(data):
    data=data.resolve()
    config=json.loads((data/'config.json').read_text(encoding='utf-8'))
    bind=validate_bind(config['bind'],config['allow_private_http'])
    port=config['port']
    if type(port) is not int or not 1<=port<=65535: raise ValueError("Invalid port.")
    if type(config['enable_write']) is not bool or type(config['allow_private_http']) is not bool:
        raise ValueError("Invalid config flags.")
    db=data/'components.db'
    with closing(backend._connect(db)) as conn: require_schema(conn,config['enable_write'])
    read=(data/'read-token.txt').read_text(encoding='ascii').strip()
    write=(data/'write-token.txt').read_text(encoding='ascii').strip() if config['enable_write'] else None
    return Server((bind,port),write_api.make_handler(db,read,write))


def serve(data,stop=None,on_ready=None):
    stop=stop or threading.Event()
    with prepare(data) as server:
        server.timeout=0.5
        if on_ready: on_ready()
        print("KI-Search inventory API at {}:{}.".format(*server.server_address),flush=True)
        # Finite timeout permits clean service shutdown without a cross-thread
        # HTTPServer.shutdown deadlock. Transactions are atomic on connections.
        while not stop.is_set(): server.handle_request()


def main(argv=None):
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    i=sub.add_parser('init');i.add_argument('--source',type=Path,required=True);i.add_argument('--data-dir',type=Path,required=True)
    i.add_argument('--bind',default='127.0.0.1');i.add_argument('--port',type=int,default=18766)
    i.add_argument('--allow-private-http',action='store_true');i.add_argument('--enable-write',action='store_true')
    for command in ('serve','check','backup'):
        x=sub.add_parser(command);x.add_argument('--data-dir',type=Path,required=True)
        if command=='serve':x.add_argument('--windows-service',action='store_true')
        if command=='backup':x.add_argument('--output',type=Path,required=True)
    args=parser.parse_args(argv)
    if args.command=='init': init(args)
    elif args.command=='check':
        with prepare(args.data_dir) as server: print("Config, DB, token files and bind verified.")
    elif args.command=='backup':
        count=checked_backup(args.data_dir/'components.db',args.output)
        if os.name!="nt": os.chmod(args.output,0o600)
        print("Backup: {} lots; SHA-256 {}".format(count,hashlib.sha256(args.output.read_bytes()).hexdigest()))
    elif args.windows_service:
        from windows_service import dispatch
        dispatch(lambda stop,ready:serve(args.data_dir,stop,ready))
    else:
        stop=threading.Event()
        for sig in (signal.SIGINT,signal.SIGTERM):
            signal.signal(sig,lambda *unused:stop.set())
        serve(args.data_dir,stop)


if __name__=='__main__':
    try: main()
    except (ValueError,OSError,sqlite3.Error) as exc:
        # Never echo credential material, configuration content or SQL parameters.
        print("Server operation failed: {}".format(type(exc).__name__),file=sys.stderr)
        sys.exit(1)
