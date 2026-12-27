"""Replaceable, read-only remote inventory projection; never a writable SQLite DB."""
import hashlib
import json
import re
from datetime import datetime, timezone
from . import client_config
from .inventory_backend import ROW_COUNT, RemoteInventory, validate_url, MAX_BODY, get_session_token
from .inventory_query import structured, filter_rows

CACHE_VERSION = 1


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def revision(rows, aliases):
    return hashlib.sha256(encode([rows, aliases])).hexdigest()


def cache_path(url):
    return client_config.config_dir() / 'cache' / (hashlib.sha256(url.encode()).hexdigest() + '.json')


def validate(snapshot, url):
    if (not isinstance(snapshot, dict) or snapshot.get('version') != CACHE_VERSION
            or snapshot.get('url') != url):
        raise ValueError('Invalid offline cache.')
    rows, aliases = snapshot.get('rows'), snapshot.get('aliases')
    if (not isinstance(rows, list) or not all(isinstance(r, list) and len(r) == ROW_COUNT
            and type(r[0]) is int and all(v is None or type(v) in (str,int,float) for v in r) for r in rows)
            or len({r[0] for r in rows}) != len(rows)
            or not isinstance(aliases, dict) or not all(isinstance(k,str) and isinstance(v,str) for k,v in aliases.items())
            or snapshot.get('revision') != revision(rows, aliases)):
        raise ValueError('Invalid offline cache.')
    datetime.fromisoformat(snapshot['updated'])
    return snapshot


def load(url):
    try:
        with cache_path(url).open('rb') as f:
            raw=f.read(MAX_BODY+1)
        if len(raw)>MAX_BODY: return None
        snap=validate(json.loads(raw),url)
        try:
            check=json.loads(cache_path(url).with_suffix('.verified').read_text(encoding='utf-8'))
            if check['revision']==snap['revision']:
                datetime.fromisoformat(check['verified'])
                snap['verified']=check['verified']
        except (OSError,ValueError,TypeError,KeyError): pass
        return snap
    except (OSError,ValueError,TypeError,KeyError): return None


def store(url, rows, aliases, previous=None):
    rev=revision(rows,aliases)
    # Keep the actual snapshot time when data has not changed.
    if previous and previous['revision']==rev and cache_path(url).is_file():
        snap=dict(previous)
        snap['verified']=datetime.now(timezone.utc).isoformat()
        client_config.atomic_write(cache_path(url).with_suffix('.verified'),encode({'revision':rev,'verified':snap['verified']}))
        return snap
    snap={'version':CACHE_VERSION,'url':url,'updated':datetime.now(timezone.utc).isoformat(),
          'revision':rev,'rows':rows,'aliases':aliases}
    validate(snap,url)
    raw=encode(snap)
    if len(raw)>MAX_BODY: raise ValueError('Offline snapshot exceeds cache size limit.')
    client_config.atomic_write(cache_path(url),raw)
    snap['verified']=snap['updated']
    client_config.atomic_write(cache_path(url).with_suffix('.verified'),encode({'revision':rev,'verified':snap['verified']}))
    return snap


def filter_snapshot(snapshot, term):
    rows,aliases=snapshot['rows'],snapshot['aliases']
    if structured(term):
        return filter_rows(rows,term,aliases)
    # Match the existing SQL LIKE search, including literal text and wildcards.
    pattern=''.join('.*' if c in '*%' else '.' if c in '?_' else re.escape(c) for c in term)
    match=re.compile(pattern,re.I|re.S).search
    return [r for r in rows if any(match(str(v)) for v in
            [r[i] for i in (1,2,3,4,5,6,7,8,9,10)]+[aliases.get(r[5],'')] if v is not None)]


def refresh(url, allow_http=False, previous_live=None, token=None):
    """Report online snapshot and live edit state, or an explicitly offline cache.
    Authentication/protocol errors do not silently authorize cache use.
    Only the data projection, never tokens or mutation states, is retained.
    """
    base=validate_url(url,allow_http)
    old=load(base)
    if previous_live and previous_live[0]['url']!=base:
        previous_live=None
    last_memory=previous_live[0] if previous_live else None
    active_token=get_session_token(base,allow_http) if token is None else token
    if not active_token:
        existing=last_memory or old
        if existing:
            return existing,{'total':len(existing['rows'])},{},[],False,' | Enter token in Settings to reconnect.'
    try:
        client=RemoteInventory(base,allow_http,token=active_token)
        caps=client.capabilities()
        stats=client.status()
        # Current v3 server returns coherent rows+aliases+state in one request;
        # newer servers also support a conditional revision for this projection.
        server_revision=None
        if caps.get('snapshot_revision'):
            previous_revision=(previous_live[1].get('snapshot_revision_id') if previous_live and previous_live[4] else None)
            result=client._request('snapshot',{'revision':previous_revision} if previous_revision else None,version=3)
            server_revision=result.get('revision')
            if result.get('unchanged'):
                if not previous_revision or server_revision!=previous_revision:
                    raise ValueError('Invalid unchanged snapshot response.')
                rows,aliases=last_memory['rows'],last_memory['aliases']
                states,known=previous_live[2:4]
            else:
                rows,aliases=result['rows'],result['aliases']
                states=result.get('states',{})
                known=result.get('known_footprints',[])
                if server_revision!=hashlib.sha256(encode([rows,aliases,states,known])).hexdigest():
                    raise ValueError('Invalid inventory revision.')
            if caps.get('writable') and (not isinstance(states,dict) or any(str(r[0]) not in states for r in rows)):
                raise ValueError('Missing live inventory revisions.')
        else:
            rows,aliases,states,known=client.editable_search('*')
        # Validate in memory even if local disk cannot be written.
        snap={'version':CACHE_VERSION,'url':base,'updated':datetime.now(timezone.utc).isoformat(),
              'revision':revision(rows,aliases),'rows':rows,'aliases':aliases}
        validate(snap,base)
        warning=''
        try:
            snap=store(base,rows,aliases,old)
        except (OSError,ValueError) as exc:
            warning=' | Cache not saved: '+str(exc)
        return snap,dict(stats,**caps,snapshot_revision_id=server_revision),states,known,True,warning
    except RuntimeError as exc:
        if str(exc) not in ('Inventory server unreachable.','Inventory server returned HTTP 503'):
            raise
        if last_memory and (not old or last_memory.get('verified',last_memory['updated'])>old.get('verified',old['updated'])):
            old=last_memory
        if not old: raise RuntimeError('Server unavailable and no offline cache exists yet.') from None
        return old,{'total':len(old['rows'])}, {},[],False,''
