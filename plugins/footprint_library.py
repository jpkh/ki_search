"""Read local KiCad footprint library names without importing pcbnew.

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import json
import os
import pathlib
import re
import sqlite3
import sys
from contextlib import closing

from .part_metadata import has_metadata

TOKENS=re.compile(r'"(?:\\.|[^"\\])*"|[()]|[^\s()]+')
VAR=re.compile(r'\$\{([^}]+)\}')


def _tree(text):
    """Minimal S-expression reader for KiCad library tables."""
    stack=[[]]
    for token in TOKENS.findall(text):
        if token=='(':
            value=[];stack[-1].append(value);stack.append(value)
        elif token==')':
            if len(stack)==1: raise ValueError('Unbalanced library table')
            stack.pop()
        else:
            if token.startswith('"'):
                try: token=json.loads(token)
                except ValueError: token=token[1:-1]
            stack[-1].append(token)
    if len(stack)!=1: raise ValueError('Unbalanced library table')
    return stack[0]


def _expand(uri,variables,base):
    uri=VAR.sub(lambda m: str(variables.get(m.group(1),m.group(0))),uri)
    # No web libraries or network shares. Only installed local .pretty paths.
    if '$' in uri or '://' in uri or uri.startswith(('//','\\\\')):
        return None
    p=pathlib.Path(os.path.expanduser(uri))
    return p if p.is_absolute() else base/p


def read_libraries(table,variables,seen=None):
    """Follow configured native library tables, retaining their exact nicknames."""
    table=pathlib.Path(table)
    seen=set() if seen is None else seen
    try:
        table=table.resolve()
        if table in seen or len(seen)>=30 or not table.is_file():
            return {}
        seen.add(table)
        tree=_tree(table.read_text(encoding='utf-8-sig'))
    except (OSError,ValueError):
        return {}
    libs={}
    root=tree[0] if tree else []
    for entry in root:
        if not isinstance(entry,list) or not entry or entry[0]!='lib':
            continue
        fields={v[0]:v[1] if len(v)>1 else '' for v in entry[1:]
                if isinstance(v,list) and v}
        if 'disabled' in fields or 'uri' not in fields:
            continue
        path=_expand(fields['uri'],variables,table.parent)
        if path is None:
            continue
        if fields.get('type')=='Table':
            libs.update(read_libraries(path,variables,seen))
        elif fields.get('type')=='KiCad' and fields.get('name') and path.suffix=='.pretty':
            libs[fields['name']]=path
    return libs


def _version_key(path):
    return tuple(int(t) for t in path.name.split('.'))


def _install_roots():
    roots=[]
    # Bundled python[ w].exe usually lives in KiCad's bin directory.
    roots.append(pathlib.Path(sys.executable).resolve().parent.parent/'share'/'kicad')
    for parent in (pathlib.Path(os.environ.get('LOCALAPPDATA','~')).expanduser()/'Programs'/'KiCad',
                   pathlib.Path(os.environ.get('ProgramFiles','~')).expanduser()/'KiCad'):
        if parent.is_dir():
            versions=[v for v in parent.iterdir() if v.is_dir() and re.fullmatch(r'\d+(?:\.\d+)*',v.name)]
            roots.extend(v/'share'/'kicad' for v in sorted(versions,key=_version_key,reverse=True))
    roots.extend(pathlib.Path(p) for p in ('/usr/share/kicad','/usr/local/share/kicad',
                  '/Applications/KiCad/KiCad.app/Contents/SharedSupport'))
    return list(dict.fromkeys(p for p in roots if (p/'footprints').is_dir()))


def _global_table():
    candidates=[]
    if os.environ.get('KICAD_CONFIG_HOME'):
        candidates.append(pathlib.Path(os.environ['KICAD_CONFIG_HOME']))
    if os.environ.get('APPDATA'):
        candidates.append(pathlib.Path(os.environ['APPDATA'])/'kicad')
    candidates.extend((pathlib.Path.home()/'.config'/'kicad',
                       pathlib.Path.home()/'Library'/'Preferences'/'kicad'))
    for parent in candidates:
        try:
            if (parent/'fp-lib-table').is_file(): return parent/'fp-lib-table'
            versions=[v for v in parent.iterdir() if v.is_dir() and re.fullmatch(r'\d+(?:\.\d+)*',v.name)]
            for version in sorted(versions,key=_version_key,reverse=True):
                if (version/'fp-lib-table').is_file(): return version/'fp-lib-table'
        except OSError:
            pass
    return None


def installed_footprint_ids():
    """Configured global native libraries; fallback to installed standard data."""
    roots=_install_roots()
    variables=dict(os.environ)
    variables.setdefault('USER_DOCS',str(pathlib.Path.home()/'Documents'))
    if roots:
        for version in range(7,15):
            variables.setdefault('KICAD{}_FOOTPRINT_DIR'.format(version),str(roots[0]/'footprints'))
        variables.setdefault('KICAD_FOOTPRINT_DIR',str(roots[0]/'footprints'))
    table=_global_table()
    libs=read_libraries(table,variables) if table else {}
    if not libs and roots:
        libs={p.stem:p for p in (roots[0]/'footprints').glob('*.pretty')}
    out=set()
    for name,folder in libs.items():
        try:
            for path in folder.glob('*.kicad_mod'):
                if path.is_file():
                    out.add(name+':'+path.stem)
        except OSError:
            pass
    return sorted(out,key=str.casefold)


def known_footprints(db_path):
    """Accepted mappings, most commonly assigned first; never review-only."""
    with closing(sqlite3.connect(pathlib.Path(db_path).resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        if not has_metadata(conn): return []
        rows=conn.execute("""SELECT footprint FROM part_metadata
             WHERE footprint_status IN ('standard_package','manual_verified')
             AND footprint<>'' GROUP BY footprint ORDER BY count(*) DESC,footprint""").fetchall()
    return [r[0] for r in rows]


def filter_choices(known,installed,query,limit=500):
    """Known IDs first; all words must match. Truncate exceptionally large lists."""
    terms=query.casefold().split()
    ids=list(dict.fromkeys(list(known)+list(installed)))
    matches=[fp for fp in ids if all(t in fp.casefold() for t in terms)]
    return matches[:limit],len(matches)
