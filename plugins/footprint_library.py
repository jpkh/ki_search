"""Read local KiCad footprint library names without importing pcbnew.

Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
import json
import os
import pathlib
import re
import sqlite3
import sys
import threading
from contextlib import closing

from .part_metadata import has_metadata

TOKENS=re.compile(r'"(?:\\.|[^"\\])*"|[()]|[^\s()]+')
VAR=re.compile(r'\$\{([^}]+)\}')
_INDEX_LOCK=threading.Lock()
_INDEX_CACHE=None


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
    # Cache only names in memory. Directory timestamps and configured paths
    # invalidate the cache automatically when footprints are added/removed.
    signature=[]
    for name,folder in sorted(libs.items()):
        try:
            signature.append((name,str(folder),folder.stat().st_mtime_ns))
        except OSError:
            signature.append((name,str(folder),None))
    signature=tuple(signature)
    global _INDEX_CACHE
    with _INDEX_LOCK:
        if _INDEX_CACHE is not None and _INDEX_CACHE[0]==signature:
            return list(_INDEX_CACHE[1])
        out=set()
        for name,folder in libs.items():
            try:
                for path in folder.glob('*.kicad_mod'):
                    if path.is_file():
                        out.add(name+':'+path.stem)
            except OSError:
                pass
        result=tuple(sorted(out,key=str.casefold))
        _INDEX_CACHE=(signature,result)
        return list(result)


def known_footprints(db_path):
    """Accepted mappings, most commonly assigned first; never review-only."""
    with closing(sqlite3.connect(pathlib.Path(db_path).resolve().as_uri()+'?mode=ro',uri=True)) as conn:
        if not has_metadata(conn): return []
        rows=conn.execute("""SELECT footprint FROM part_metadata
             WHERE footprint_status IN ('standard_package','manual_verified')
             AND footprint<>'' GROUP BY footprint ORDER BY count(*) DESC,footprint""").fetchall()
    return [r[0] for r in rows]


def _package_match(fp,package,description=''):
    """Name-based suggestion only; does not validate any land pattern."""
    package=(package or '').strip()
    if not package: return False
    lib,_,name=fp.partition(':')
    if re.fullmatch(r'\d{4}',package):
        # Match the imperial size in the native name, not the metric
        # suffix (e.g. R_01005_0402Metric is NOT a 0402 imperial part).
        sizes=dict(zip(('0201','0402','0603','0805','1206','1210','2010','2512'),
                       ('0603','1005','1608','2012','3216','3225','5025','6332')))
        metric=sizes.get(package)
        if not metric: return False
        prefixes={'Resistor_SMD':'R','Capacitor_SMD':'C','Inductor_SMD':'L',
                  'LED_SMD':'LED','Diode_SMD':'D','Fuse':'Fuse'}
        prefix=prefixes.get(lib)
        if not prefix or not re.match(r'^'+prefix+'_'+package+'_'+metric+r'Metric(?:_|$)',name,re.I):
            return False
        families=[
            (r'\b(?:MLCC|ceramic capacitors?|capacitors?)\b','Capacitor_SMD'),
            (r'\bresistors?\b','Resistor_SMD'),
            (r'\b(?:inductors?|ferrite beads?)\b','Inductor_SMD'),
            (r'\b(?:LEDs?|light emitting diodes?)\b','LED_SMD'),
        ]
        for pattern,family in families:
            if re.search(pattern,description or '',re.I):
                return lib==family
        return True
    # Strip dimensions in parentheses; match the normalized family and pins.
    base=re.sub(r'\([^)]*\)','',package).strip()
    tokens=re.findall(r'[A-Za-z]+|[0-9]+',base)
    wanted=''.join(tokens).casefold()
    if len(wanted)<3: return False
    pattern=r'(?<![A-Za-z0-9])'+r'[-_ ]?'.join(map(re.escape,tokens))+r'(?![A-Za-z0-9])'
    if not re.search(pattern,name,re.I): return False
    # Plain SOT-23 is not a suggestion for numbered SOT-23 variants.
    if wanted=='sot23' and re.search(r'SOT[-_ ]?23[-_ ]?\d',name,re.I):
        return False
    return True


def suggested_footprints(package,description,known,installed,limit=24):
    """Small package-matching shortlist followed by familiar used IDs."""
    used=list(dict.fromkeys(known))
    matches=[fp for fp in used if _package_match(fp,package,description)]
    fresh=[fp for fp in installed if fp not in used
           and _package_match(fp,package,description)]
    # Select plain standard land patterns before hand-solder, thermal-pad,
    # optional variant and other long alternate names.
    fresh.sort(key=lambda fp: (any(t in fp.lower() for t in
                 ('handsolder','hand_solder','thermal','thermalvias')) or bool(re.search(r'[-_]N\d+',fp,re.I)),
                 len(fp.partition(':')[2]),fp.casefold()))
    return list(dict.fromkeys(matches+fresh[:limit]+used))


def filter_choices(known,installed,query,limit=100,aliases=None):
    """Instant word search. Prefix matches first, then substring matches."""
    terms=query.casefold().split()
    ids=list(dict.fromkeys(list(known)+list(installed)))
    aliases=aliases or {}
    matches=[fp for fp in ids if all(t in (fp+' '+aliases.get(fp,'')).casefold() for t in terms)]
    if terms:
        word=terms[0]
        def rank(fp):
            lib,_,name=fp.casefold().partition(':')
            alias=aliases.get(fp,'').casefold()
            if name==word or alias==word: return 0
            if name.startswith(word) or alias.startswith(word): return 1
            if lib.startswith(word): return 2
            return 3
        matches.sort(key=rank)
    return matches[:limit],len(matches)
