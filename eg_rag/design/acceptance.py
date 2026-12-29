"""Verify the registered immutable files again at goal completion."""
import json

from .chat import DesignArtifacts


def verify_delivery(task, knowledge, *, simulation=False):
    kind = task['plan']['deliverable']
    turn = task['rounds'][-1]
    designs = (turn.get('result') or {}).get('designs') or []
    if not designs:
        raise ValueError('本轮没有实际设计产物，不能用文字或旧产物代替。')
    store = DesignArtifacts(knowledge)
    design = store.get(designs[-1]['design_id'])
    identifier = design['design_id']
    if design.get('session_id') != task['session_id']:
        raise ValueError('设计产物不属于本任务，请在当前任务中重新核验。')
    allowed = {'tmp117_design','tmp117_pcb'} if kind == 'tmp117_schematic' else {kind}
    if design.get('kind') not in allowed or design['status'] != 'verified' or design['checks'].get('passed') is not True:
        raise ValueError('最新设计类型不符或没有通过核验。')
    writes = {'build_tmp117_pcb','build_tmp117_schematic','build_topology_project',
              'edit_kicad_project','import_kicad_project'}
    last = next((event['result'] for event in reversed(turn['tools']) if event['name'] in writes), None)
    if last is not None and (last.get('error') or last.get('design_id') != identifier):
        raise ValueError('最后一次设计操作未成功。')
    revision = kind == 'kicad_revision'
    board = design['kind'] != 'tmp117_design'
    keys = {'schematic','netlist','erc','bundle'}
    if board:
        keys.update({'pcb','drc'})
        if design.get('pcb',{}).get('passed') is not True:
            raise ValueError('PCB 尚未通过核验。')
    if not revision:
        keys.update({'comparison','validation'})
        if board:
            keys.update({'pcb_validation','pcb_parity'})
        if kind == 'topology_pcb':
            if design.get('family')=='multi':
                keys.update({'circuit','bom','electrical','revisions'})
                if 'selection' in design:
                    keys.update({'selection','lceda'})
                    if 'pro' in design:
                        keys.update({'pro','pro_project'})
            if design.get('family') == 'signal_chain':
                keys.update({'circuit','bom'})
                if design.get('chain_plan'):
                    keys.add('plan')
            if not task['plan'].get('family') or design.get('family') != task['plan']['family']:
                raise ValueError('拓扑与目标不一致。')
        else:
            keys.add('requirements')
    else:
        from .imported_project import ImportedProjects
        projects = ImportedProjects(knowledge)
        name = design.get('project')
        head = projects._head(name)
        if not head or head[1] != identifier:
            raise ValueError('工程已有更新，请先读取当前修订。')
        if task['plan'].get('requires_edit') and not (design.get('parent_revision') and design.get('operations')):
            raise ValueError('只完成导入或复查，尚未执行要求的修改。')
        if design.get('parent_revision'):
            keys.update({'before_netlist','comparison'})
        keys.update(item['key'] for item in design['files'])
    if simulation:
        keys.update({'simulation','waveform','spice_deck'})
    reports = {}
    checked_files = {}
    for key in keys:
        path, _ = store.file(identifier, key)
        checked_files[key] = path
        if key in {'simulation','validation','comparison','requirements','pcb_validation','pcb_parity','erc','drc'}:
            reports[key] = json.loads(path.read_text(encoding='utf-8'))
            if not isinstance(reports[key], dict):
                raise ValueError('检查报告格式错误。')
            if key not in {'erc','drc'} and reports[key].get('passed') is not True:
                raise ValueError(key + ' 未通过。')
    sheets = reports['erc'].get('sheets')
    if not isinstance(sheets,list) or not sheets or any(
            not isinstance(sheet,dict) or sheet.get('violations') != [] for sheet in sheets):
        raise ValueError('ERC 报告不完整或存在未解决项。')
    drc = reports.get('drc', {})
    if board and any(drc.get(key) != [] for key in ('violations','unconnected_items','schematic_parity')):
        raise ValueError('DRC 报告不完整或存在未解决项。')
    proof = {'passed':True, 'method':'产物 SHA256、网表、ERC' + ('、DRC' if board else ''),
             'design_id':identifier, 'requirements':design.get('requirements'), 'ignored_checks':drc.get('ignored_checks',[])}
    if design.get('family')=='multi':
        from .board_planner import select
        from .m0 import compare_netlist
        from .topologies import specification
        from ..integrations.kicad import digest
        request = '\n'.join([task.get('goal',''),task.get('acceptance',''),*task.get('feedback',[])])
        if 'selection' in design:
            from ..integrations.lceda import check
            frozen=json.loads(checked_files['selection'].read_text(encoding='utf8'))
            comparison={}
            from ..integrations import pro,lcsc
            catalog=frozen.pop('catalog')
            if lcsc.requested(request) or catalog.get('native') or 'pro' in design:
                if not design.get('pro') or catalog.get('quotes',{}).get('currency')!='CNY':
                    raise ValueError('缺少专业版回执或商城报价')
                native=json.loads(checked_files['pro'].read_text(encoding='utf8'))
                if native!=design['pro']:
                    raise ValueError('专业版回执已变化')
                pro.verify(native,json.loads(checked_files['circuit'].read_text(encoding='utf8')))
            target=select(request,catalog,comparison)
            if comparison!=frozen or comparison!=design['selection']:
                raise ValueError('候选排序或选择条件与工程不符。')
            check(json.loads(checked_files['lceda'].read_text(encoding='utf8')),
                  json.loads(checked_files['circuit'].read_text(encoding='utf8')))
        else:
            target=select(request)
        revisions=json.loads(checked_files['revisions'].read_text(encoding='utf8'))
        report=json.loads(checked_files['electrical'].read_text(encoding='utf8'))
        if (not revisions or revisions!=design['revisions'] or revisions[-1]['violations']
                or report!=design['electrical'] or report['status']!='within_limits'
                or report['netlist_sha256']!=digest(checked_files['netlist'])):
            raise ValueError('板内电气核验及修订与最终网表不一致。')
        target.update(straps=revisions[-1]['straps'],pullup=revisions[-1]['pullup'],
                      layout=revisions[-1].get('layout',0))
        spec=specification(**target)
        if (json.loads(checked_files['circuit'].read_text(encoding='utf8'))!=json.loads(json.dumps(spec))
                or not compare_netlist(spec,checked_files['netlist'])['passed']):
            raise ValueError('同板需求、器件或网表与实际修订不符。')
        proof.update(modules=target['modules'],revisions=len(revisions),electrical=report['status'])
    if design.get('family') == 'signal_chain':
        from .m0 import compare_netlist
        from .topologies import specification
        spec = specification('signal_chain', **design['requirements'])
        circuit = json.loads(checked_files['circuit'].read_text(encoding='utf8'))
        if (circuit != json.loads(json.dumps(spec)) or not compare_netlist(spec,checked_files['netlist'])['passed']
                or design.get('blocks') != spec['blocks']):
            raise ValueError('组合电路描述、连接顺序或实际网表与需求不一致。')
        proof.update(blocks=spec['blocks'],calculations=spec['calculations'])
        from ..agent.analog_goal import proposal
        from .planning import verify_components, verify_transfer
        request = '\n'.join([task.get('goal',''),task.get('acceptance',''),*task.get('feedback',[])])
        expected = proposal(request)
        if expected or design.get('chain_plan'):
            if (not expected or 'error' in expected or expected != design.get('chain_plan')
                    or json.loads(checked_files['plan'].read_text(encoding='utf8')) != expected
                    or expected['selected']['arguments'] != dict(family='signal_chain',**design['requirements'])):
                raise ValueError('信号链方案与原始目标、器件版本或生成参数不符。')
            verify_components(expected['goal'],circuit)
            if simulation:
                verify_transfer(expected['goal'],reports['simulation']['measured'],measured=True)
            proof.update(goal=expected['goal'], device=expected['device'])
    if simulation:
        from ..integrations.kicad import digest
        report = reports['simulation']
        if (report != design.get('simulation') or not report.get('measured')
                or report.get('family') != design.get('family')
                or report.get('requirements') != design.get('requirements')
                or report.get('netlist_sha256') != digest(checked_files['netlist'])):
            raise ValueError('仿真报告与本轮工程不匹配。')
        proof.update(simulation=report, method=proof['method']+'、ngspice 简化仿真')
    if revision:
        proof.update(project=name, parent_revision=design.get('parent_revision'))
        if design.get('parent_revision'):
            from .kicad_topology import compare, read_netlist
            delta = reports['comparison']
            before,after = (read_netlist(checked_files[k]) for k in ('before_netlist','netlist'))
            expected = compare(before,after,design['operations'])
            if not expected['passed'] or any(delta.get(k)!=v for k,v in expected.items()):
                raise ValueError('重新读取的网表与计划或差异报告不一致。')
            if delta.get('unexpected') != [] or delta.get('components_match') is not True:
                raise ValueError('存在计划外网表变更。')
            if delta.get('routes') and delta.get('routing',{}).get('passed') is not True:
                raise ValueError('缺少指定网络的布线核验。')
            proof.update(changed_pins=delta['changed_pins'], operations=design['operations'])
    return proof
