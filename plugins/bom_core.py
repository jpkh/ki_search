"""Read-only BOM matching. Copyright (c) 2026 Jani Hirvinen, GPL-3.0."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

from .part_metadata import canonical_supplier

SIZES = ('0201','0402','0603','0805','1206','1210','2010','2512')
L_SIZES = SIZES + ('1008','1010','1812','2220')


def norm(v):
    return str(v or '').strip().casefold()


@dataclass(frozen=True)
class Component:
    ref: str
    value: str
    footprint: str
    fields: dict
    path: str = ''


@dataclass(frozen=True)
class Candidate:
    supplier: str
    pn: str
    mpn: str
    maker: str
    package: str
    footprint: str
    description: str
    located: int
    unlocated: int
    locations: tuple
    reason: str


@dataclass(frozen=True)
class Match:
    components: tuple
    status: str
    candidates: tuple
    warnings: tuple


def field(comp, *names):
    fields = {norm(k): str(v or '').strip() for k,v in comp.fields.items()}
    return next((fields[norm(n)] for n in names if fields.get(norm(n))), '')


def explicit_ids(comp):
    return {s: v for s, v in (
        ('LCSC', field(comp, 'LCSC', 'LCSC Part Number', 'LCSC Part #')),
        ('DK', field(comp, 'DigiKey', 'Digi-Key', 'DigiKey Part Number')),
        ('MOUSER', field(comp, 'Mouser', 'Mouser Part Number'))) if v}


def group_components(components):
    groups = {}
    for c in components:
        # Never combine unlike field sets, even if the nominal values agree.
        k = (c.value, c.footprint, tuple(sorted((norm(k),norm(v))
             for k,v in c.fields.items() if norm(k) not in ('reference','value'))))
        groups.setdefault(k, []).append(c)
    return list(groups.values())


def package_size(fp):
    m = re.search(r'(?:^|:|_)(?:R|C)_('+'|'.join(SIZES)+r')(?:_|$)', fp)
    if not m:
        m = re.match(r'^Inductor_SMD:L_('+'|'.join(L_SIZES)+r')(?:_|$)', fp)
    return m.group(1) if m else ''


def passive_kind(c):
    if re.match(r'^Resistor_SMD:R_', c.footprint):
        return 'R'
    if re.match(r'^Capacitor_SMD:C_', c.footprint):
        return 'C'
    if re.match(r'^Inductor_SMD:L_', c.footprint):
        return 'L'
    return ''


def passive_value(text, kind):
    """Parse only a complete value token; keep resistor M/m distinction."""
    t = str(text).strip().replace('µ','u').replace('μ','u').replace('Ω','').replace('ohm','').replace('Ohm','')
    try:
        if kind == 'R':
            m = re.fullmatch(r'(\d+)([RrKkMm])(\d+)', t)
            if m:
                a, unit, b = m.groups()
                return Decimal(a+'.'+b)*{'r':1,'k':1000,'M':1000000,'m':Decimal('.001')}[unit if unit in ('M','m') else unit.lower()]
            m = re.fullmatch(r'(\d+(?:\.\d+)?)([RrKkMm]?)', t)
            if m:
                a, unit = m.groups()
                return Decimal(a)*{'':1,'r':1,'k':1000,'M':1000000,'m':Decimal('.001')}[unit if unit in ('M','m') else unit.lower()]
        elif kind in ('C','L'):
            suffix='[fF]' if kind=='C' else '[hH]'
            m = re.fullmatch(r'(\d+(?:\.\d+)?)([pPnNuUmM]?)'+suffix,t)
            if m:
                a, unit = m.groups()
                return Decimal(a)*{'':1,'p':Decimal('1e-12'),'n':Decimal('1e-9'),'u':Decimal('1e-6'),'m':Decimal('1e-3')}[unit.lower()]
    except (InvalidOperation, KeyError):
        pass
    return None


def voltage(text):
    vals = {Decimal(n)*(1000 if scale else 1) for n,scale in
            re.findall(r'(?<![\w.])(\d+(?:\.\d+)?)\s*([kK]?)\s*[vV](?:[dD][cC])?(?![\w])', str(text))}
    return next(iter(vals)) if len(vals)==1 else None


def value_token(text, kind):
    if kind=='R':
        return re.findall(r'(?<![\w.])\d+(?:\.\d+)?(?:[RrKkMm]\d+|[RrKkMm](?:\s*\u03a9)?|\s*\u03a9)(?![\w.])',text)
    suffix='[hH]' if kind=='L' else '[fF]'
    return re.findall(r'(?<![\w.])\d+(?:\.\d+)?\s*[pPnNuU\u00b5\u03bcm]?'+suffix+r'(?![\w.])',text)


def nominal(c):
    kind=passive_kind(c)
    if not kind:
        return None
    value=passive_value(c.value,kind)
    if value is None:
        tokens = value_token(c.value,kind)
        values = {passive_value(v.replace(' ',''),kind) for v in tokens} - {None}
        value=next(iter(values)) if len(values)==1 else None
    return value


def catalog(rows):
    parts=defaultdict(list)
    for row in rows:
        ident=(canonical_supplier(row[14]), str(row[1] or '').strip(),
               str(row[2] or '').strip(), str(row[3] or '').strip())
        if ident[0] and ident[1]:
            parts[tuple(norm(x) for x in ident)].append((ident,row))
    result=[]
    for records in parts.values():
        ident=records[0][0]
        rs=[x[1] for x in records]
        # Conflicting metadata is not evidence that a package fits.
        packages={str(r[4] or '').strip() for r in rs}
        fps={str(r[5] or '').strip() for r in rs}
        descriptions={str(r[6] or '').strip() for r in rs}
        pkg=next(iter(packages)) if len(packages)==1 else ''
        fp=next(iter(fps)) if len(fps)==1 else ''
        desc=next(iter(descriptions)) if len(descriptions)==1 else ''
        located=unlocated=0
        locations=set()
        seen=set()
        for r in rs:
            if r[0] in seen:
                continue
            seen.add(r[0])
            try:
                qty=max(0,int(r[7] or 0))
            except (ValueError,TypeError):
                qty=0
            loc=str(r[10] or '').strip()
            if loc and loc!='+++':
                located += qty
                locations.add(loc)
            else:
                unlocated += qty
        result.append(Candidate(*ident,pkg,fp,desc,located,unlocated,tuple(sorted(locations)), ''))
    return result


def with_reason(part, reason):
    from dataclasses import replace
    return replace(part, reason=reason)


def availability_warning(parts,required):
    if not parts or any(p.located>=required for p in parts):
        return ''
    if any(p.located+p.unlocated>=required for p in parts):
        return 'Purchased quantity sufficient; storage location unassigned'
    return 'Estimated total purchase quantity below required'


def match_group(group, parts, copies=1):
    c=group[0]
    ids=explicit_ids(c)
    mpn=field(c,'MPN','Mfg Part Nr','Manufacture Part Number','Manufacturer Part Number','Mfr Part Number')
    if not mpn and not passive_kind(c) and re.search(r'[A-Za-z]', c.value) and re.search(r'\d',c.value) and len(c.value)>=4:
        # Many ICs carry their exact MPN as Value. It is not a fuzzy match.
        if any(norm(p.mpn)==norm(c.value) for p in parts):
            mpn=c.value
    maker=field(c,'Manufacturer','Mfr')
    kind=passive_kind(c)
    size=package_size(c.footprint)
    warnings=[]
    if not c.footprint or ':' not in c.footprint:
        warnings.append('Missing footprint ID')
    hits=[]
    conflict=False
    for p in parts:
        id_hit=any(p.supplier==s and norm(p.pn)==norm(v) for s,v in ids.items())
        mpn_hit=bool(mpn and norm(p.mpn)==norm(mpn))
        if id_hit or mpn_hit:
            if (mpn and not mpn_hit) or (maker and norm(maker)!=norm(p.maker)) or (p.supplier in ids and not id_hit):
                conflict=True
                continue
            reason='Supplier ID' if id_hit else 'MPN'
            hits.append(with_reason(p,reason))
    if hits and not conflict:
        # Explicit mismatches are warnings, not a request to change footprint.
        for p in hits:
            if (p.footprint and c.footprint and p.footprint!=c.footprint) or (size and p.package and p.package!=size):
                warnings.append('Inventory footprint/package differs')
                break
        # Explicit identities take precedence, but do not override a known
        # discrepancy in the value or voltage printed on the board.
        target=nominal(c)
        volts=voltage(c.value) or voltage(field(c,'Voltage','Rated Voltage'))
        for p in hits:
            if kind and target is not None:
                vals={passive_value(x.replace(' ',''),kind)
                      for x in value_token(p.description,kind)} - {None}
                if len(vals)==1 and target not in vals:
                    warnings.append('Inventory nominal value differs')
                rating=voltage(p.description) if kind=='C' else None
                if kind=='C' and volts is not None and rating is not None and rating<volts:
                    warnings.append('Inventory voltage rating below required')
        for s,v in ids.items():
            if not any(p.supplier==s and norm(p.pn)==norm(v) for p in hits):
                warnings.append('Other explicit supplier ID not found')
        status='Exact ID' if len(hits)==1 else 'Multiple exact IDs'
    else:
        status='Conflict' if conflict else ('ID not found' if ids or mpn else 'Missing')
        hits=[]
        target=nominal(c)
        volts=voltage(c.value) or voltage(field(c,'Voltage','Rated Voltage'))
        if kind and size and target is not None:
            for p in parts:
                if p.package!=size:
                    continue
                desc=p.description
                if kind=='R' and not re.search(r'\bresistors?\b',desc,re.I):
                    continue
                if kind=='C' and not re.search(r'\b(?:MLCC|ceramic capacitors?)\b',desc,re.I):
                    continue
                if kind=='L' and (not re.search(r'\binductors?\b',desc,re.I) or re.search(r'\b(?:ferrite beads?|common mode|coupled inductors?)\b',desc,re.I)):
                    continue
                values={passive_value(x.replace(' ',''),kind) for x in value_token(desc,kind)} - {None}
                if values!={target}:
                    continue
                rating=voltage(desc) if kind=='C' else None
                if kind=='C' and volts is not None and (rating is None or rating<volts):
                    continue
                reason='Value + package'
                if kind=='C':
                    reason += ' + voltage' if volts is not None else ' (voltage unspecified)'
                if kind=='L':
                    reason='Inductance + package; verify current/DCR/type'
                    if not p.footprint:
                        reason += '; footprint unverified'
                if p.footprint and p.footprint!=c.footprint:
                    reason += '; footprint differs'
                hits.append(with_reason(p,reason))
            if hits and status=='Missing':
                status='Suggested'
        # An unmatched explicit identifier remains a warning even with suggestions.
    if hits and kind=='L':
        warnings.append('Verify inductor current/DCR/type')
        if any(not p.footprint for p in hits):
            warnings.append('Inventory footprint unverified')
    hits.sort(key=lambda p:(p.footprint!=c.footprint, p.located<len(group)*copies,
                            -(p.located+p.unlocated), -p.located, p.supplier,p.pn))
    if hits and not any(p.located>=len(group)*copies for p in hits):
        warnings.append(availability_warning(hits,len(group)*copies))
    if not hits:
        if conflict:
            warnings.append('Supplier ID / MPN / manufacturer conflict')
        elif ids or mpn:
            warnings.append('Exact supplier ID or MPN absent from inventory')
        elif not kind:
            warnings.append('No exact MPN/supplier ID; use manual search')
        elif not size or nominal(c) is None:
            warnings.append('Passive value or standard package not recognized')
        else:
            warnings.append('No compatible value/package/voltage candidate')
    return Match(tuple(group),status,tuple(hits),tuple(dict.fromkeys(warnings)))


def match_bom(components, rows, copies=1):
    parts=catalog(rows)
    return [match_group(group,parts,copies) for group in group_components(components)]
