"""Read-only extraction of current board and saved schematic warnings."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from .bom_core import Component


def snapshot(board):
    if board is None:
        raise ValueError('No active PCB.')
    parts=[]
    skipped=0
    for fp in board.GetFootprints():
        if fp.IsDNP() or fp.IsExcludedFromBOM():
            skipped+=1
            continue
        parts.append(Component(str(fp.GetReference()),str(fp.GetValue()),
            str(fp.GetFPIDAsString()),dict(fp.GetFieldsText()),
            str(fp.GetPath().AsString())))
    return str(board.GetFileName()), tuple(parts), skipped


def schematic_warnings(xml, components):
    refs={c.ref:c for c in components}
    warnings=[]
    for comp in ET.fromstring(xml).findall('./components/comp'):
        ref=comp.get('ref','')
        properties={p.get('name','').lower() for p in comp.findall('./property')}
        if properties.intersection(('dnp','exclude_from_bom','exclude_from_board')):
            continue
        fp=(comp.findtext('footprint') or '').strip()
        if not fp:
            warnings.append(ref+': schematic symbol has no assigned footprint')
        elif ref not in refs:
            warnings.append(ref+': in saved schematic, not in current fitted PCB BOM')
        elif refs[ref].footprint!=fp:
            warnings.append(ref+': PCB and saved schematic footprint differ')
    return warnings


def saved_schematic_check(board_path, components):
    if not board_path:
        return ['Unsaved board: cannot check schematic-only components.']
    schematic=Path(board_path).with_suffix('.kicad_sch')
    if not schematic.is_file():
        return ['Matching saved schematic not found; PCB-only check.']
    exe=shutil.which('kicad-cli')
    if not exe:
        # Under Windows, the CLI is normally beside pcbnew.exe or python.exe.
        local=Path(sys.executable).parent/'kicad-cli.exe'
        exe=str(local) if local.is_file() else None
    if not exe:
        return ['KiCad CLI unavailable; PCB-only check.']
    try:
        with tempfile.TemporaryDirectory(prefix='ki-search-bom-') as tmp:
            out=Path(tmp)/'netlist.xml'
            proc=subprocess.run([exe,'sch','export','netlist','--format','kicadxml',
                '-o',str(out),str(schematic)],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                timeout=60,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if proc.returncode or not out.is_file():
                return ['Saved schematic could not be exported; PCB-only check.']
            return schematic_warnings(out.read_bytes(),components)
    except (OSError,ValueError,ET.ParseError,subprocess.TimeoutExpired):
        return ['Saved schematic check failed; PCB-only check.']
