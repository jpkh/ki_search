"""Guarded schematic metadata and explicit BOM exclusion writeback. No PCB/footprint/value/net edits.
Copyright (c) 2026 Jani Hirvinen, GPL-3.0.
"""
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from .bom_core import field, norm, package_size, passive_kind, nominal, value_token, passive_value, voltage, regulator_conflict, generic_family, passive_lot_conflict, lot_descriptions

ALIASES = {
    'MPN': ('MPN','Mfg Part Nr','Manufacture Part Number','Manufacturer Part Number','Mfr Part Number'),
    'LCSC': ('LCSC','LCSC Part Number','LCSC Part #'),
    'DigiKey': ('DigiKey','Digi-Key','DigiKey Part Number'),
    'Mouser': ('Mouser','Mouser Part Number'),
    'Manufacturer': ('Manufacturer','Mfr'),
}
SUPPLIER = {'LCSC':'LCSC','DK':'DigiKey','MOUSER':'Mouser'}
TOKEN = re.compile(r'\s+|\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


@dataclass
class Atom:
    text: str
    start: int
    end: int

    @property
    def value(self):
        return json.loads(self.text) if self.text.startswith('"') else self.text


@dataclass
class Node:
    items: list
    start: int
    end: int = 0

    @property
    def name(self):
        return self.items[0].value if self.items and isinstance(self.items[0],Atom) else ''

    def children(self,name):
        return [x for x in self.items[1:] if isinstance(x,Node) and x.name==name]

    def child(self,name):
        xs=self.children(name)
        return xs[0] if len(xs)==1 else None

    def value(self,index=1):
        try:
            a=self.items[index]
            return a.value if isinstance(a,Atom) else ''
        except IndexError:
            return ''


def parse(text):
    stack=[]; roots=[]; pos=0
    for m in TOKEN.finditer(text):
        if m.start()!=pos:
            raise ValueError('Unsupported schematic text at character '+str(pos))
        pos=m.end(); token=m.group()
        if token.isspace():
            continue
        if token=='(':
            node=Node([],m.start())
            (stack[-1].items if stack else roots).append(node)
            stack.append(node)
        elif token==')':
            if not stack:
                raise ValueError('Unbalanced schematic.')
            stack.pop().end=m.end()
        else:
            if not stack:
                raise ValueError('Unexpected schematic text.')
            stack[-1].items.append(Atom(token,m.start(),m.end()))
    if pos!=len(text) or stack or len(roots)!=1 or roots[0].name!='kicad_sch':
        raise ValueError('Not a valid native schematic.')
    return roots[0]


def properties(symbol):
    # KiCad permits unrelated custom fields (including names that differ only
    # by case). Index all occurrences without deleting or rewriting any.
    p={}
    for node in symbol.children('property'):
        k=node.value(1)
        if k:
            p.setdefault(norm(k),[]).append(node)
    return p


def prop(p,name):
    nodes=p.get(norm(name),[])
    if len(nodes)>1:
        raise ValueError('Ambiguous schematic field '+name+'; resolve duplicate names in the symbol properties.')
    if not nodes:
        return ''
    x=nodes[0]
    if len(x.items)<3 or not isinstance(x.items[2],Atom):
        raise ValueError('Malformed schematic field '+name+'.')
    return x.value(2)


def must_child(node,name):
    child=node.child(name)
    if child is None:
        raise ValueError('Missing or ambiguous '+name)
    return child


def locked(paths):
    for directory in {p.parent for p in paths}:
        if any(directory.glob('*.kicad_sch.lck')):
            raise ValueError('Close the Schematic Editor before applying assignments: '+str(directory))


def read_sheets(root):
    """Follow actual sheet UUIDs; reject external or repeated-sheet edits."""
    folder=root.parent
    data={}; targets={}; file_count=Counter(); refs=Counter()
    def visit(path,prefix,ancestors):
        path=path.resolve()
        if path in ancestors or not path.is_file() or path.suffix!='.kicad_sch':
            raise ValueError('Unresolved or recursive schematic sheet.')
        try:
            path.relative_to(folder)
        except ValueError:
            raise ValueError('External schematic sheet; automatic edits are disabled.')
        if path not in data:
            raw=path.read_bytes()
            # Preserve exact bytes outside the selected properties, including CRLF.
            text=raw.decode('utf-8')
            data[path]=(raw,text,parse(text))
        _,_,tree=data[path]
        path_uuid=prefix or '/'+must_child(tree,'uuid').value()
        file_count[path]+=1
        for symbol in tree.children('symbol'):
            uid=must_child(symbol,'uuid').value()
            ident=path_uuid+'/'+uid
            if ident in targets:
                raise ValueError('Duplicate schematic UUID path.')
            p=properties(symbol)
            instances=symbol.child('instances')
            matching=[]
            if instances:
                for project in instances.children('project'):
                    for instance in project.children('path'):
                        if instance.value()==path_uuid:
                            matching.append(must_child(instance,'reference').value())
            if len(set(matching))>1:
                raise ValueError('Ambiguous schematic instance reference.')
            ref=matching[0] if matching else prop(p,'Reference')
            targets[ident]=(path,symbol,p,ref)
            if ref:
                refs[ref]+=1
        for sheet in tree.children('sheet'):
            uid=must_child(sheet,'uuid').value()
            p=properties(sheet)
            child=prop(p,'Sheetfile') or prop(p,'Sheet file')
            if not child or '${' in child or Path(child).is_absolute():
                raise ValueError('Unresolved/external schematic sheet path.')
            visit(path.parent/child,path_uuid+'/'+uid,ancestors|{path})
    visit(root,'',set())
    return data,targets,file_count,refs


@dataclass
class Plan:
    root: Path
    original: dict
    updated: dict
    changes: tuple
    # (reference, actual field name, previous text, replacement text)
    selected_fields: dict
    exclusions: tuple = ()


def prepare(board_path, assignments, exclusions=()):
    """Preview exact procurement assignments and explicit BOM-only exclusions."""
    assignments=tuple(assignments)
    exclusions=tuple(exclusions)
    if not board_path or not (assignments or exclusions):
        raise ValueError('Save the board and select a candidate or BOM exclusion first.')
    if any(candidate is None for _,candidate in assignments):
        raise ValueError('Missing candidate for procurement assignment.')
    root=Path(board_path).with_suffix('.kicad_sch').resolve()
    data,targets,counts,refs=read_sheets(root)
    locked(data)
    edits={}; changes=[]; selected_fields={}; selected=set()
    root_uuid='/'+must_child(data[root][2],'uuid').value()
    for c,candidate in assignments+tuple((c,None) for c in exclusions):
        # Native pcbnew footprint paths omit the schematic root UUID; some
        # board generators include it. Resolve only these two exact forms,
        # never a reference-only or suffix search. Track the canonical path
        # so the same symbol cannot be selected through both representations.
        keys=set()
        if c.path and c.path.startswith('/') and c.path!='/':
            keys={key for key in (c.path,root_uuid+c.path) if key in targets}
        if len(keys)!=1 or keys.intersection(selected):
            raise ValueError(c.ref+': PCB does not have a unique matching schematic UUID. Update PCB from schematic first.')
        key=keys.pop()
        selected.add(key)
        path,symbol,p,ref=targets[key]
        if ref!=c.ref or refs[ref]!=1 or counts[path]!=1:
            raise ValueError(c.ref+': reference mismatch, multi-unit or reused sheet. Edit manually.')
        if prop(p,'Value')!=c.value or prop(p,'Footprint')!=c.footprint or not c.footprint:
            raise ValueError(c.ref+': PCB and schematic value/footprint differ or are missing.')
        for name,value in [('dnp','yes'),('in_bom','no'),('on_board','no')]:
            node=symbol.child(name)
            if node and node.value()==value:
                raise ValueError(c.ref+': schematic symbol is excluded or DNP.')
        if candidate is None:
            # Permit only the explicit, native in_bom yes -> no change. Never
            # mark DNP or on_board, and do not infer missing legacy attributes.
            flags={name:must_child(symbol,name) for name in ('in_bom','dnp','on_board')}
            if any(len(flag.items)!=2 or not isinstance(flag.items[1],Atom) for flag in flags.values()):
                raise ValueError(c.ref+': malformed schematic flags; edit manually.')
            if any(flags[name].value()!=value for name,value in (('in_bom','yes'),('dnp','no'),('on_board','yes'))):
                raise ValueError(c.ref+': BOM/DNP/on-board flags differ; refresh the PCB first.')
            atom=flags['in_bom'].items[1]
            edits.setdefault(path,[]).append((atom.start,atom.end,'no'))
            changes.append((c.ref,'Exclude from BOM','No','Yes'))
            selected_fields.setdefault(c.ref,set()).add('exclude_from_bom')
            continue
        # A known incompatible passive cannot be assigned just by changing its
        # purchasing fields. A different land-pattern ID alone remains a warning.
        mismatch=regulator_conflict(c,candidate) if generic_family(c)=='U' else ''
        if mismatch:raise ValueError(c.ref+': '+mismatch+'.')
        lot_conflict=passive_lot_conflict(c,candidate) if passive_kind(c) else ''
        if lot_conflict:raise ValueError(c.ref+': '+lot_conflict+'.')
        size=package_size(c.footprint)
        if size and candidate.package and size!=candidate.package:
            raise ValueError(c.ref+': selected inventory package differs from the PCB. No footprint edits are allowed.')
        kind=passive_kind(c)
        target=nominal(c)
        if kind and target is not None:
            vals={passive_value(x.replace(' ',''),kind) for x in value_token(candidate.description,kind)} - {None}
            if len(vals)==1 and target not in vals:
                raise ValueError(c.ref+': selected nominal value differs.')
            required=voltage(c.value) or voltage(field(c,'Voltage','Rated Voltage'))
            ratings=[voltage(d) for d in lot_descriptions(candidate)] if kind=='C' else []
            actual=min(ratings) if ratings and all(v is not None for v in ratings) else None
            if kind=='C' and required is not None and actual is None:
                raise ValueError(c.ref+': selected capacitor voltage rating is unknown; verify its rating manually.')
            if kind=='C' and required is not None and actual is not None and actual<required:
                raise ValueError(c.ref+': selected capacitor voltage is below required.')
        supplier=SUPPLIER.get(candidate.supplier)
        if not supplier or not candidate.pn or not candidate.mpn or not candidate.maker:
            raise ValueError(c.ref+': unsupported supplier or incomplete identity; edit manually.')
        if not re.fullmatch(r'[A-Za-z0-9._+/# -]{1,120}',candidate.pn):
            raise ValueError(c.ref+': invalid supplier identifier.')
        desired={'MPN':candidate.mpn,supplier:candidate.pn,'Manufacturer':candidate.maker}
        for canonical in ('MPN','Manufacturer','LCSC','DigiKey','Mouser'):
            nodes=[node for n in ALIASES[canonical] for node in p.get(norm(n),[])]
            if len(nodes)>1:
                raise ValueError(c.ref+': ambiguous '+canonical+' fields ('+', '.join(n.value(1) for n in nodes)+'). Resolve these symbol properties manually.')
        old_mpn=next((prop(p,n) for n in ALIASES['MPN'] if prop(p,n)),'')
        for other in ('LCSC','DigiKey','Mouser'):
            if other!=supplier and any(prop(p,n) for n in ALIASES[other]):
                if not old_mpn or norm(old_mpn)!=norm(candidate.mpn):
                    raise ValueError(c.ref+': another supplier code would become stale. Resolve it manually.')
        at=must_child(symbol,'at')
        # Coordinates copied verbatim; new metadata fields are hidden.
        if not all(re.fullmatch(r'-?\d+(?:\.\d+)?',at.value(i)) for i in (1,2)):
            raise ValueError('Unsupported symbol position.')
        e=edits.setdefault(path,[])
        insertion=[]
        for canonical,value in desired.items():
            value=str(value)
            if not value.strip() or len(value)>240 or any(ord(x)<32 for x in value):
                raise ValueError(c.ref+': invalid metadata text.')
            nodes=[node for n in ALIASES[canonical] for node in p.get(norm(n),[])]
            if len(nodes)>1:
                raise ValueError(c.ref+': ambiguous '+canonical+' fields ('+', '.join(n.value(1) for n in nodes)+'). Resolve these symbol properties manually.')
            node=nodes[0] if nodes else None
            if node and (len(node.items)<3 or not isinstance(node.items[2],Atom)):
                raise ValueError(c.ref+': malformed '+canonical+' field.')
            name=node.value(1) if node else canonical
            old=node.value(2) if node else ''
            # Stale board metadata must not overwrite newly edited schematic fields.
            board_old=field(c,*ALIASES[canonical])
            if old!=board_old and norm(old)!=norm(value):
                raise ValueError(c.ref+': schematic '+name+' changed since the PCB was synchronized.')
            if old==value:
                continue
            encoded=json.dumps(value,ensure_ascii=False)
            if node:
                atom=node.items[2]
                if not isinstance(atom,Atom):
                    raise ValueError('Malformed metadata field.')
                e.append((atom.start,atom.end,encoded))
            else:
                insertion.append(' (property '+json.dumps(name)+' '+encoded+' (at '+at.value(1)+' '+at.value(2)+' 0) (hide yes) (effects (font (size 1.27 1.27))))')
            changes.append((c.ref,name,old,value))
            selected_fields.setdefault(c.ref,set()).add(name)
        if insertion:
            last=max(x.end for x in symbol.children('property'))
            e.append((last,last,''.join(insertion)))
    updated={}
    for path, spans in edits.items():
        raw,text,_=data[path]
        last=len(text)+1
        for a,b,v in sorted(spans,reverse=True):
            if b>last or a>b:
                raise ValueError('Overlapping metadata edits.')
            text=text[:a]+v+text[b:]
            last=a
        if text.encode('utf-8')!=raw:
            parse(text)
            updated[path]=text.encode('utf-8')
    return Plan(root,{p:v[0] for p,v in data.items()},updated,tuple(changes),selected_fields,tuple(c.ref for c in exclusions))


def cli_path():
    exe=shutil.which('kicad-cli')
    local=Path(sys.executable).parent/'kicad-cli.exe'
    return exe or (str(local) if local.is_file() else None)


def export_xml(exe,root,out):
    r=subprocess.run([exe,'sch','export','netlist','--format','kicadxml','-o',str(out),str(root)],
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=60,
                     creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if r.returncode or not out.is_file():
        raise ValueError('KiCad rejected the staged schematic. No project edits made.')
    return ET.fromstring(out.read_bytes())


def structural(tree,selected):
    """Compare every exported component and net, excluding only selected metadata."""
    def shape(n):
        return (n.tag,tuple(sorted(n.attrib.items())),(n.text or '').strip(),
                tuple(sorted((shape(x) for x in n),key=repr)))
    comps=[]
    for c in tree.findall('./components/comp'):
        names=selected.get(c.get('ref'),set())
        for fields in c.findall('fields'):
            for item in list(fields):
                if item.get('name') in names:
                    fields.remove(item)
            # Ignore empty fields container if it was added with new fields.
            if not list(fields):
                c.remove(fields)
        for item in c.findall('property'):
            if item.get('name') in names:
                c.remove(item)
        comps.append(shape(c))
    return tuple(sorted(comps,key=repr)),shape(tree.find('nets')) if tree.find('nets') is not None else ()


def candidate_fields(tree,changes):
    lookup={c.get('ref'):c for c in tree.findall('./components/comp')}
    for ref,name,_,desired in changes:
        if name=='Exclude from BOM':
            continue  # checked against native XML below
        c=lookup.get(ref)
        if c is None:
            raise ValueError('Assigned reference is missing in staged netlist.')
        vals=[x.text or '' for x in c.findall('./fields/field') if x.get('name')==name]
        vals += [x.get('value','') for x in c.findall('./property') if x.get('name')==name]
        if desired not in vals or any(x!=desired for x in vals):
            raise ValueError(ref+': metadata was not preserved by KiCad export.')


def check_exclusions(before,after,refs):
    """KiCad XML retains excluded symbols and nets; only the marker may change."""
    for ref in refs:
        for tree,expected in ((before,False),(after,True)):
            comps=[c for c in tree.findall('./components/comp') if c.get('ref')==ref]
            if len(comps)!=1:
                raise ValueError(ref+': exclusion target is missing or ambiguous in the native netlist.')
            props=[p for p in comps[0].findall('property') if p.get('name')=='exclude_from_bom']
            if expected:
                if len(props)!=1 or props[0].attrib!={'name':'exclude_from_bom'} or list(props[0]) or (props[0].text or '').strip():
                    raise ValueError(ref+': native KiCad exclusion marker was not set.')
            elif props:
                raise ValueError(ref+': native KiCad already excludes this symbol; refresh PCB.')


def validate(plan):
    exe=cli_path()
    if not exe:
        raise ValueError('KiCad CLI required for safe schematic writeback.')
    with tempfile.TemporaryDirectory(prefix='ki-search-writeback-') as tmp:
        tmp=Path(tmp)
        stage=tmp/'stage'
        for path,raw in plan.original.items():
            dst=stage/path.relative_to(plan.root.parent)
            dst.parent.mkdir(parents=True,exist_ok=True)
            dst.write_bytes(raw)
        pro=plan.root.with_suffix('.kicad_pro')
        if pro.is_file():
            shutil.copyfile(pro,stage/pro.name)
        staged_root=stage/plan.root.name
        before=export_xml(exe,staged_root,tmp/'before.xml')
        for path,raw in plan.updated.items():
            (stage/path.relative_to(plan.root.parent)).write_bytes(raw)
        after=export_xml(exe,staged_root,tmp/'after.xml')
        candidate_fields(after,plan.changes)
        check_exclusions(before,after,plan.exclusions)
        if structural(before,plan.selected_fields)!=structural(after,plan.selected_fields):
            raise ValueError('KiCad netlist changed outside the selected metadata; no project edits made.')


def check_current(plan):
    locked(plan.original)
    for path,raw in plan.original.items():
        if path.resolve()!=path or path.read_bytes()!=raw:
            raise ValueError('Schematic changed since preview. Reopen BOM review.')


def atomic_write(path,raw):
    mode=stat.S_IMODE(path.stat().st_mode)
    fd,tmp=tempfile.mkstemp(prefix='.ki-search-',suffix='.tmp',dir=str(path.parent))
    try:
        with os.fdopen(fd,'wb') as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        os.chmod(tmp,mode)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def apply(plan):
    """Only call after user reviews and explicitly confirms the preview."""
    if not plan.updated:
        return None
    check_current(plan)
    validate(plan)
    check_current(plan)
    backup=Path(tempfile.mkdtemp(prefix='KI-Search-BOM-backup-',dir=str(plan.root.parent)))
    for path in plan.updated:
        dest=backup/path.relative_to(plan.root.parent)
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(plan.original[path])
        if dest.read_bytes()!=plan.original[path]:
            raise ValueError('Backup verification failed. No project edits made.')
    check_current(plan)
    changed=[]
    try:
        for path,raw in plan.updated.items():
            locked(plan.original)
            if path.read_bytes()!=plan.original[path]:
                raise ValueError('Schematic changed after backup.')
            atomic_write(path,raw)
            changed.append(path)
            if path.read_bytes()!=raw:
                raise ValueError('Schematic write verification failed.')
    except Exception as exc:
        incomplete=[]
        for path in reversed(changed):
            try:
                if path.read_bytes()!=plan.updated[path]:
                    raise ValueError('Concurrent edit')
                atomic_write(path,plan.original[path])
            except Exception:
                incomplete.append(str(path))
        if incomplete:
            raise RuntimeError('Writeback interrupted; some files need manual recovery from '+str(backup)) from exc
        raise RuntimeError('Writeback cancelled; original files restored. Backup: '+str(backup)) from exc
    return backup
