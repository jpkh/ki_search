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
    lot_rows: tuple = ()

    @property
    def metadata_variants(self):
        return tuple(sorted({tuple(str(r[i] or '').strip() for i in (4,5,6)) for r in self.lot_rows}))

    @property
    def display_description(self):
        if self.description:return self.description
        return ' | '.join(d for d in lot_descriptions(self) if d)

    @property
    def metadata_warning(self):
        variants=self.metadata_variants
        if len({v[0] for v in variants})>1 or len({v[1] for v in variants})>1 or len({description_key(v[2]) for v in variants})>1:
            return 'Lot metadata differs; verify supplier specifications'
        return ''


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


def description_key(text):
    """Normalize harmless supplier wording, without conflating M/m or units."""
    t=' '.join(str(text or '').split())
    return re.sub(r'\b(resistor|capacitor|inductor)s?\b',lambda m:m.group(1).lower(),t,flags=re.I)


def lot_descriptions(part):
    variants=getattr(part,'metadata_variants',())
    return tuple(sorted({v[2] for v in variants})) if variants else (part.description,)


def lot_packages(part):
    variants=getattr(part,'metadata_variants',())
    return {v[0] for v in variants if v[0]} if variants else {part.package} - {''}


def passive_values(description,kind):
    return {passive_value(x.replace(' ',''),kind) for x in value_token(description,kind)} - {None}


def passive_lot_conflict(c,p):
    """Known incompatible purchase-lot specs must not be hidden by grouping."""
    size=package_size(c.footprint)
    if size and any(pkg!=size for pkg in lot_packages(p)):
        return 'Inventory package differs'
    kind=passive_kind(c)
    target=nominal(c)
    if not kind or target is None:return ''
    required=voltage(c.value) or voltage(field(c,'Voltage','Rated Voltage'))
    for desc in lot_descriptions(p):
        vals=passive_values(desc,kind)
        if vals and vals!={target}:return 'Inventory nominal value differs or conflicts'
        actual=voltage(desc) if kind=='C' else None
        if kind=='C' and required is not None and actual is not None and actual<required:return 'Inventory voltage rating below required'
    return ''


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
        desc=min(descriptions) if len({description_key(d) for d in descriptions})==1 else ''
        located=unlocated=0
        locations=set()
        seen=set()
        lots=[]
        for r in rs:
            if r[0] in seen:
                continue
            seen.add(r[0])
            lots.append(tuple(r))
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
        result.append(Candidate(*ident,pkg,fp,desc,located,unlocated,tuple(sorted(locations)), '', tuple(lots)))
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


# Review-only fallbacks deliberately do not claim pinout/electrical compatibility.
# Direct IDs and conservative passive suggestions still take precedence.
FAMILY_PATTERNS={
    'R': r'\bresistors?\b', 'C': r'\b(?:capacitors?|MLCC)\b',
    'L': r'\binductors?\b', 'FB': r'\bferrite beads?\b',
    'LED': r'\bLEDs?\b|light.emitting diode', 'D': r'\bdiodes?\b|rectifiers?',
    'Q': r'\b(?:transistors?|MOSFETs?|JFETs?|IGBTs?)\b',
    'U': r'\b(?:ICs?|regulators?|converters?|controllers?|amplifiers?|switches?|logic|microcontrollers?|drivers?|processors?|memory|transceivers?|isolators?|sensors?)\b',
    'Y': r'\b(?:crystals?|oscillators?|resonators?)\b',
    'J': r'\b(?:connectors?|headers?|sockets?|jacks?|terminals?|receptacles?)\b',
    'SW': r'\b(?:switches?|buttons?)\b', 'F': r'\bfuses?\b|resettable fuse',
    'K': r'\brelays?\b', 'BZ': r'\b(?:buzzers?|speakers?)\b',
}


def generic_family(c):
    if c.footprint.startswith('LED_') or re.match(r'^LED\d',c.ref,re.I):
        return 'LED'
    if c.footprint.startswith('Crystal:'):
        return 'Y'
    if c.footprint.startswith('Connector'):
        return 'J'
    if c.footprint.startswith('Diode_'):
        return 'D'
    if c.footprint.startswith('TestPoint:') or re.match(r'^TP\d',c.ref,re.I):
        return 'TP'
    match=re.match(r'^[A-Za-z]+',c.ref)
    ref=match.group().upper() if match else ''
    return 'J' if ref in ('P','CN','CON','X') else ref


def package_hint(text):
    """Coarse native/package description family, never a trusted footprint ID."""
    t=str(text or '').upper().replace(' ','')
    # Supplier SOT25 / SOT-25-5 denotes the five-lead SOT-23 family.
    # Coarse review evidence only, not a land-pattern approval.
    if re.fullmatch(r'SOT[-_]?25(?:[-_]?5)?',t):return 'SOT23-5'
    # Standard chips, LED packages, and crystal body-size/pin-count forms.
    m=re.search(r'(?:^|:|_)(?:R_|C_|L_|LED_)?(0201|0402|0603|0805|1008|1010|1206|1210|1812|2010|2220|2512)(?:_|$|\()',t)
    if m:return 'CHIP'+m.group(1)
    m=re.search(r'(?:SMD_?|CRYSTAL_SMD_?)(\d{4})[-_](\d+)(?:PIN|P)(?:_|$|\()',t)
    if m:return 'CRYSTAL'+m.group(1)+'-'+m.group(2)
    m=re.search(r'(?:SOT|SOD|TO)[-_]?(\d+[A-Z]*)(?:[-_](\d+))?',t)
    if m:
        prefix=re.search(r'SOT|SOD|TO',m.group()).group()
        pins=m.group(2)
        if prefix=='SOT' and m.group(1)=='23' and pins=='3':pins=None
        # SOT-223 names may count the tab as a fourth terminal. This is
        # coarse review evidence only, not a land-pattern equivalence.
        if prefix=='SOT' and m.group(1)=='223' and pins in ('3','4'):pins=None
        return prefix+m.group(1)+('-'+pins if pins else '')
    m=re.search(r'(?:SOIC|SOP|TSSOP|SSOP|MSOP|QSOP|VQFN|WQFN|TQFN|QFN|DFN|WSON|LQFP|TQFP|QFP|DIP)[-_]?(\d+)',t)
    if m:
        family=re.match(r'[A-Z]+',m.group()).group()
        return ('SO' if family in ('SOIC','SOP') else family)+m.group(1)
    m=re.search(r'(?<![A-Z])(?:SMA|SMB|SMC)(?![A-Z])',t)
    if m:return m.group()
    m=re.search(r'(?:P(?:ITCH)?[=_-]?)(\d+(?:\.\d+)?)MM',t)
    if m:return 'PITCH'+str(Decimal(m.group(1)).normalize())
    return ''


def frequency(text):
    values={Decimal(n)*({'k':1000,'m':1000000,'':1}[u.lower()])
            for n,u in re.findall(r'(?<![\w.])(\d+(?:\.\d+)?)\s*([kKmM]?)\s*[hH][zZ](?![\w])',str(text))}
    return next(iter(values)) if len(values)==1 else None


def model_evidence(value,p):
    # Related orderable codes are evidence for review, not interchangeable parts.
    v=re.sub(r'[^A-Z0-9]','',str(value).upper())
    mpn=re.sub(r'[^A-Z0-9]','',str(p.mpn).upper())
    if len(v)<4 or not re.search(r'[A-Z]',v) or not re.search(r'\d',v):return False
    if re.match(r'^(?:SOT|SOD|SOIC|SOP|QFN|DFN|LED|RESISTOR|CAPACITOR|INDUCTOR)',v):return False
    if len(v)>=5 and len(mpn)>=5:
        prefix=common_prefix(v,mpn)
        if len(prefix)>=5 and re.search(r'[A-Z]',prefix) and re.search(r'\d',prefix):return True
    token=str(value).strip().upper()
    return bool(re.fullmatch(r'[A-Z][A-Z0-9-]{3,30}',token) and re.search(r'(?<![A-Z0-9])'+re.escape(token)+r'(?![A-Z0-9])',p.description.upper()))


def common_prefix(a,b):
    i=0
    for x,y in zip(a,b):
        if x!=y:break
        i+=1
    return a[:i]


def connector_form(text):
    # Broad connector type only; mating style, dimensions, pinout, etc. must
    # still be checked. Never infer a particular jack from category text.
    forms=set(re.findall(r'RJ(?:45|11|12)|USB[-_ ]?[ABC](?=\b|_)|HDMI|MICRO[-_ ]?USB|MINI[-_ ]?USB',str(text).upper()))
    return {re.sub(r'[^A-Z0-9]','',f) for f in forms}


# Fixed-output voltage is not interchangeable with input / maximum voltage.
LDO_RE = r'\bLDO\b|low[ -]drop\s*out|linear\s+voltage\s+regulators?|voltage\s+regulators?\s*[-,]\s*linear'
NON_LDO_RE = r'\bbattery\s+chargers?\b|\b(?:buck|boost|switching)\s+(?:regulators?|converters?)\b|\b(?:EEPROM|flash memory|load drivers?|power distribution switches?)\b'
_VNUM = r'(\d+(?:\.\d+)?)\s*(m?)V'


def _decimal_voltage(n,scale):
    return Decimal(n)/(1000 if scale.lower()=='m' else 1)


def output_voltage(text):
    """Only explicit output/fixed voltage evidence; never infer from VIN rating."""
    t=str(text or '')
    values=set()
    patterns=(r'(?<![\w.])'+_VNUM+r'\s*(?:fixed\s+)?(?:positive\s+|negative\s+)?output(?:\s+voltage)?\b',
              r'\b(?:Vout|output\s+voltage)\s*[:=]?\s*'+_VNUM+r'(?![\w.])',
              r'\bfixed\s+(?:positive\s+)?'+_VNUM+r'(?![\w.])',
              r'(?<![\w.])'+_VNUM+r'\s+(?:positive\s+)?fixed\b')
    for pat in patterns:
        values.update(_decimal_voltage(n,u) for n,u in re.findall(pat,t,re.I))
    return next(iter(values)) if len(values)==1 else None


def model_output(mpn,maker=''):
    # Verified manufacturer ordering codes, not a universal model-number heuristic.
    # Diodes AP2112 datasheet p12: voltage appears explicitly after package code.
    m=re.fullmatch(r'AP2112(?:K|M|R5A?)-(1\.2|1\.8|2\.5|2\.6|3\.3)(?:V|TRG1|G1)?',str(mpn).strip(),re.I)
    if m:return Decimal(m.group(1))
    # TI TLV75709PDBVR orderable variant: 0.9 V fixed output.
    if norm(maker) in ('ti','texas instruments') and norm(mpn)=='tlv75709pdbvr':return Decimal('0.9')
    return None


def regulator_requirement(c):
    value=c.value
    model=field(c,'MPN','Mfg Part Nr','Manufacture Part Number','Manufacturer Part Number','Mfr Part Number')
    desc=field(c,'Description')
    v=model_output(value)
    model_v=model_output(model)
    ldo=bool(v is not None or model_v is not None or re.search(LDO_RE,value+' '+desc,re.I))
    # The schematic value / description is authoritative over a previously
    # selected purchasing MPN. An incorrect assignment must not redefine VOUT.
    suffix=re.search(r'-(\d+\.\d+)V?$',value,re.I)
    if v is None and suffix:v=Decimal(suffix.group(1))
    if ldo and v is None:
        v=voltage(value) or output_voltage(desc) or output_voltage(value) or model_v
    if ldo and v is not None and re.search(r'\bnegative\s+(?:fixed\s+)?output\b|\bLDO\s+-\d',value+' '+desc,re.I):v=-abs(v)
    return ldo,v


def _regulator_evidence_one(p):
    v=model_output(p.mpn,p.maker)
    is_ldo=bool(v is not None or re.search(LDO_RE,p.description,re.I))
    if re.search(NON_LDO_RE,p.description,re.I):return False,None
    if is_ldo:
        # Do not mistake explicitly adjustable/negative outputs for positive fixed outputs.
        if re.search(r'\b(?:adjustable|negative)\s+(?:fixed\s+)?output\b|\bnegative\s+fixed\b',p.description,re.I):return True,None
        explicit=output_voltage(p.description)
        if v is not None and explicit is not None and v!=explicit:return False,None
        v=v if v is not None else explicit
        if v is None and re.search(r'\bfixed\b',p.description,re.I):
            # Some supplier rows have only a single fixed voltage token.
            if not re.search(r'\b(?:input|VIN|maximum|range)\b|[~–]',p.description,re.I):v=voltage(p.description)
    return is_ldo,v


def regulator_evidence(p):
    # Inspect lot descriptions independently; conflicting supplier information
    # cannot prove a common output voltage even if the MPN is identical.
    from types import SimpleNamespace
    evidence=[_regulator_evidence_one(SimpleNamespace(mpn=p.mpn,maker=p.maker,description=d)) for d in lot_descriptions(p)]
    if not all(ldo for ldo,v in evidence):return False,None
    outputs={v for ldo,v in evidence}
    return True,next(iter(outputs)) if len(outputs)==1 else None


def regulator_conflict(c,p):
    """Block known incompatible manual choices; sparse data remains manual review."""
    ldo,target=regulator_requirement(c)
    from types import SimpleNamespace
    for desc in lot_descriptions(p):
        if ldo and re.search(NON_LDO_RE,desc,re.I):return 'Selected part is not a linear regulator'
        actual_ldo,actual=_regulator_evidence_one(SimpleNamespace(mpn=p.mpn,maker=p.maker,description=desc))
        if target is not None and actual_ldo and actual is not None and actual!=target:
            return 'Selected regulator output voltage differs'
        model_v=model_output(p.mpn,p.maker)
        reported=output_voltage(desc)
        if ldo and model_v is not None and reported is not None and model_v!=reported:
            return 'Selected regulator lot voltage conflicts with model'
    return ''


def review_candidates(c,parts):
    family=generic_family(c)
    if family=='TP':return []  # Bare board features are not purchasable parts.
    kind=passive_kind(c) or (family if family in ('R','C','L') else '')
    target=nominal(c) if passive_kind(c) else (passive_value(c.value,kind) if kind else None)
    if kind and target is None:
        vals={passive_value(v.replace(' ',''),kind) for v in value_token(c.value,kind)}-{None}
        target=next(iter(vals)) if len(vals)==1 else None
    volts=voltage(c.value) or voltage(field(c,'Voltage','Rated Voltage'))
    freq=frequency(c.value) if family=='Y' else None
    boardpkg=package_hint(c.footprint)
    forms=connector_form(c.footprint+' '+c.value) if family=='J' else set()
    pattern=FAMILY_PATTERNS.get(family)
    require_ldo,output=regulator_requirement(c) if family=='U' else (False,None)
    result=[]
    for p in parts:
        if not p.mpn or not p.pn:continue
        mapped=bool(c.footprint and p.footprint==c.footprint)
        partpkg=package_hint(p.package) or package_hint(p.footprint)
        pkg=bool(boardpkg and partpkg==boardpkg)
        if boardpkg and partpkg and not pkg and not mapped:continue
        model_value=field(c,'MPN','Mfg Part Nr','Manufacture Part Number','Manufacturer Part Number','Mfr Part Number') or c.value
        model=model_evidence(model_value,p)
        connector=bool(forms.intersection(connector_form(p.description+' '+p.mpn)))
        samefamily=bool(pattern and re.search(pattern,p.description,re.I))
        is_ldo,actual_output=regulator_evidence(p) if family=='U' else (False,None)
        if require_ldo or (output is not None and is_ldo and model):
            if not is_ldo or (output is not None and actual_output!=output):continue
            if not (mapped or pkg or model):continue
            samefamily=True
        if family=='D' and re.search(r'\bLEDs?\b',p.description,re.I):samefamily=False
        evidence=[]
        score=0
        if mapped:evidence.append('verified inventory footprint ID');score+=8
        elif pkg:evidence.append('package family');score+=4
        if model:
            evidence.append('related model/description');score+=12
            score+=min(12,len(common_prefix(re.sub(r'[^A-Z0-9]','',model_value.upper()),re.sub(r'[^A-Z0-9]','',p.mpn.upper()))))
        if connector:evidence.append('connector form');score+=6
        if samefamily:evidence.append('component family');score+=2
        if is_ldo and output is not None and actual_output==output:
            evidence.append('fixed output '+str(output)+'V');score+=12
        if kind:
            descs=lot_descriptions(p)
            if target is None or any(passive_values(d,kind)!={target} or not re.search(FAMILY_PATTERNS[kind],d,re.I) for d in descs):continue
            if kind=='L' and any(re.search(r'\b(?:ferrite beads?|common mode|coupled inductors?)\b',d,re.I) for d in descs):continue
            if passive_lot_conflict(c,p):continue
            if p.metadata_warning:evidence.append(p.metadata_warning)
            if not (mapped or pkg or not partpkg):continue
            evidence.append('nominal value');score+=6
        elif freq is not None:
            if frequency(p.description)!=freq or not samefamily:continue
            evidence.append('frequency');score+=8
        elif not (mapped or model or ((pkg or connector) and samefamily)):
            continue
        if not (mapped or pkg):evidence.append('package not verified')
        result.append((score,with_reason(p,'REVIEW ONLY: '+', '.join(evidence)+'; verify specifications and pinout')))
    # If a related model exists, don't bury it among generic package peers.
    if any('related model/description' in p.reason for _,p in result):
        result=[(score,p) for score,p in result if 'related model/description' in p.reason or 'verified inventory footprint ID' in p.reason]
    result.sort(key=lambda x:(-x[0],-x[1].located,-x[1].unlocated,x[1].supplier,x[1].pn))
    return [p for _,p in result[:20]]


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
            if p.metadata_warning:warnings.append(p.metadata_warning)
            lot_conflict=passive_lot_conflict(c,p) if kind else ''
            if lot_conflict:warnings.append(lot_conflict)
            mismatch=regulator_conflict(c,p) if generic_family(c)=='U' else ''
            if mismatch:warnings.append(mismatch)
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
                if p.package!=size or p.metadata_warning:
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
    review=False
    if not hits and not conflict:
        hits=review_candidates(c,parts)
        if hits:
            review=True
            if status=='Missing':status='Review only'
            warnings.append('Review only: no confirmed electrical match')
    if hits and kind=='L':
        warnings.append('Verify inductor current/DCR/type')
        if any(not p.footprint for p in hits):
            warnings.append('Inventory footprint unverified')
    if not review:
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
