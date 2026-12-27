"""Structured passive-value and package searches shared by desktop pickers."""
import re
from decimal import Decimal
from types import SimpleNamespace
from .bom_core import passive_value, value_token, package_hint, L_SIZES, regulator_evidence

SYMBOLS=('\u03a9','\u00b5','\u00b1','\u00b0')
FAMILY={'R':r'\b(?:resistors?|jumpers?)\b','C':r'\b(?:capacitors?|MLCC)\b','L':r'\binductors?\b'}


def units(text):
    return re.sub(r'ohms?', '\u03a9', str(text or ''),flags=re.I).replace('\u00b5','u').replace('\u03bc','u')


def tokens(query):
    text=units(query).strip()
    text=re.sub(r'(?<=\d)\s+(?=(?:[pPnNuUmMkK]?[fFhH\u03a9]|[rR])(?:\s|$))','',text)
    return text.split()


def exact_value(token):
    token=units(token)
    if re.fullmatch(r'\d+(?:\.\d+)?[pPnNuUmM]?[fF]',token):kind='C'
    elif re.fullmatch(r'\d+(?:\.\d+)?[pPnNuUmM]?[hH]',token):kind='L'
    elif re.fullmatch(r'\d+(?:\.\d+)?(?:[RrKkMm](?:\d+|\u03a9)?|\u03a9)',token):kind='R'
    else:return None
    value=passive_value(token,kind)
    return (kind,value) if value is not None else None


def structured(query):
    ts=tokens(query)
    return len(ts)>1 or bool(ts and (exact_value(ts[0]) or ts[0] in L_SIZES or ts[0].casefold()=='ldo'))


def _text_match(token, fields):
    pattern=re.escape(token.casefold()).replace(r'\*','.*').replace(r'\?','.')
    return any(re.search(pattern,units(x).casefold()) for x in fields)


def matches(query,package,footprint,description,fields,mpn='',maker=''):
    ts=tokens(query)
    ldo_query=any(t.casefold()=='ldo' for t in ts)
    if ldo_query:
        is_ldo,vout=regulator_evidence(SimpleNamespace(mpn=mpn,maker=maker,description=description))
        if not is_ldo:return False
    for token in ts:
        if ldo_query and token.casefold()=='ldo':continue
        if ldo_query:
            mv=re.fullmatch(r'(\d+(?:\.\d+)?)(m?)v',token,re.I)
            if mv:
                required=Decimal(mv.group(1))/(1000 if mv.group(2).lower()=='m' else 1)
                if vout!=required:return False
                continue
        exact=exact_value(token)
        if exact:
            kind,value=exact
            desc=units(description)
            if not re.search(FAMILY[kind],desc,re.I):return False
            vals={passive_value(t.replace(' ',''),kind) for t in value_token(desc,kind)}-{None}
            if value not in vals:return False
        elif token in L_SIZES:
            if str(package or '').strip()!=token and package_hint(footprint)!='CHIP'+token:return False
        elif not _text_match(token,fields):return False
    return True


def filter_rows(rows,query,aliases=None):
    aliases=aliases or {}
    return [r for r in rows if matches(query,r[4],r[5],r[6],
            tuple(r[i] for i in (1,2,3,4,5,6,7,8,9,10,14))+(aliases.get(r[5],''),),r[2],r[3])]


def filter_parts(parts,query):
    # Search each original lot before displaying one deduplicated part identity.
    # Never discard a match just because descriptions/packages differ across orders.
    # AND terms must match within a single lot, not be assembled across different lots.
    out=[]
    for p in parts:
        if p.lot_rows:
            found=any(matches(query,r[4],r[5],r[6],tuple(r[i] for i in (1,2,3,4,5,6,7,8,9,10,14))+(p.supplier,),r[2],r[3]) for r in p.lot_rows)
        else:
            found=matches(query,p.package,p.footprint,p.description,(p.pn,p.mpn,p.maker,p.package,p.footprint,p.description,p.supplier,*p.locations),p.mpn,p.maker)
        if found:out.append(p)
    return out
