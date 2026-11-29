"""Requirements -> CAD -> actual findings -> bounded local repair -> repeat checks."""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from .m0 import build, write_json
from .repair import repair_schematic
from .tmp117 import compile_circuit, validate_circuit, normalize, verify_rules
from ..integrations.kicad import digest


def preview(source,destination):
    """Crop the *viewport* of KiCad's SVG; keep CAD/PDF exports untouched."""
    Path(destination).write_bytes(preview_bytes(Path(source).read_bytes()))


def preview_bytes(content):
    root=ET.fromstring(content)
    box=[float(v) for v in root.attrib['viewBox'].split()]
    if abs(box[2]/box[3]-297/210)>.02:return content
    # The supported TMP117 layout occupies this area in mm on the A4 sheet.
    scale=box[2]/297
    root.set('viewBox',' '.join(str(v*scale) for v in (16,35,137,85)))
    root.set('width','960');root.set('height','596');root.set('preserveAspectRatio','xMidYMid meet')
    return ET.tostring(root,encoding='utf-8',xml_declaration=True)


def run_design(root, request_path, out, max_repairs=2, after_first_build=None):
    root=Path(root);out=Path(out);out.mkdir(parents=True,exist_ok=True)
    request=json.loads(Path(request_path).read_text(encoding='utf-8'))
    req=request['requirements'];rules=request['rules']
    verify_rules(rules)
    normalize({k:v for k,v in req.items() if k!='assumed_fields'},rules)
    spec=compile_circuit(req,rules,root);semantic=validate_circuit(spec,req,rules)
    write_json(out/'requirements.json',req);write_json(out/'request.json',request)
    write_json(out/'requirements-check.json',semantic)
    if not semantic['passed']:raise ValueError('Circuit does not satisfy immutable requirements')
    baseline=json.dumps(spec,sort_keys=True);spec_path=out/'design-spec.json';write_json(spec_path,spec)
    attempts=[];previous=None;final=None
    for number in range(max_repairs+1):
        current=out/'attempts'/str(number);current.mkdir(parents=True,exist_ok=True)
        if previous:
            for path in previous.iterdir():
                if path.is_file() and path.name in ('tmp117_m0.kicad_sch','parts.lock.json'):shutil.copy2(path,current/path.name)
        checks=build(root,spec_path,current,regenerate=number==0)
        # Only used by fault-injection checks, never exposed as tool/CLI input.
        if number==0 and after_first_build:
            after_first_build(current/'tmp117_m0.kicad_sch')
            checks=build(root,spec_path,current,regenerate=False)
        attempt={'attempt':number,'passed':checks['passed'],'schematic_sha256':digest(current/'tmp117_m0.kicad_sch')}
        attempts.append(attempt);final=current
        if checks['passed']:break
        if number>=max_repairs:attempt['stop_reason']='repair_budget_exhausted';break
        comparison=json.loads((current/'reports/netlist-comparison.json').read_text(encoding='utf-8'))
        erc=json.loads((current/'reports/erc.json').read_text(encoding='utf-8'))
        patched=out/'attempts'/f'patch-{number}.kicad_sch';shutil.copy2(current/'tmp117_m0.kicad_sch',patched)
        repair=repair_schematic(patched,spec,comparison,erc);attempt['repair']=repair
        if not repair['changed']:attempt['stop_reason']='unsupported_finding';break
        # Keep the original attempt intact, and pass only its repaired CAD onward.
        staging=out/'attempts'/f'patched-{number}';staging.mkdir(exist_ok=True)
        shutil.copy2(patched,staging/'tmp117_m0.kicad_sch');shutil.copy2(current/'parts.lock.json',staging/'parts.lock.json')
        previous=staging
        if json.dumps(json.loads(spec_path.read_text(encoding='utf-8')),sort_keys=True)!=baseline:raise ValueError('Requirements/circuit baseline changed during repair')
    for path in final.rglob('*'):
        if path.is_file():
            target=out/path.relative_to(final);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,target)
    write_json(out/'firmware-init.json',spec['firmware'])
    write_json(out/'reports/requirements-check.json',semantic)
    trace={'passed':checks['passed'],'repairs_applied':sum('repair' in a and a['repair']['changed'] for a in attempts),
           'max_repairs':max_repairs,'attempts':attempts,'requirements_unchanged':True}
    write_json(out/'reports/repair-history.json',trace)
    summary=json.loads((out/'reports/validation-summary.json').read_text(encoding='utf-8'))
    summary.update(scope='TMP117 requirements, pin/net parity and ERC; firmware emitted but not executed',
                   requirements_passed=semantic['passed'],repairs_applied=trace['repairs_applied'])
    if request.get('pcb') is not None:
        summary['schematic_passed']=summary['passed'];summary['pcb_requested']=True
        pcb_result={'passed':False,'stage_error':'Schematic validation did not pass; PCB generation skipped'}
        if summary['schematic_passed']:
            from .pcb import build_board
            try:pcb_result=build_board(root,out,request['pcb'])
            except (OSError,ValueError,subprocess.SubprocessError) as exc:
                pcb_result={'passed':False,'stage_error':str(exc),'drc_exit_code':None}
        write_json(out/'reports/pcb-validation.json',pcb_result)
        summary['pcb_passed']=pcb_result['passed'];summary['passed']=summary['schematic_passed'] and pcb_result['passed']
        summary['scope']='TMP117 schematic, PCB pad parity, constrained layout, offline routing and KiCad DRC'
        if pcb_result['passed']:summary['not_validated']=['functional simulation','EMC / thermal performance','manufacturing and assembly acceptance','hardware functional verification']
    write_json(out/'reports/validation-summary.json',summary)
    preview(next((out/'rendered-svg').glob('*.svg')),out/'preview.svg')
    manifest=json.loads((out/'manifest.json').read_text(encoding='utf-8'))
    manifest['artifacts']={p.relative_to(out).as_posix():digest(p) for p in sorted(out.rglob('*')) if p.is_file() and p.name!='manifest.json'}
    write_json(out/'manifest.json',manifest)
    return summary
