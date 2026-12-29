"""Isolated EDA execution and workspace-scoped artifact delivery."""
import json
import sqlite3
import subprocess
import threading
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from ..integrations.kicad import digest
from .tmp117 import CARD, load_rules, normalize
from .pcb import board_options

ROOT=Path(__file__).resolve().parents[2]
BUILD_LOCK=threading.Lock()
FILES={
    'pdf':('schematic.pdf','原理图 PDF','application/pdf'),
    'schematic':('tmp117_m0.kicad_sch','KiCad 原理图','application/octet-stream'),
    'netlist':('netlist.xml','回读网表','application/xml'),
    'erc':('reports/erc.json','ERC 报告','application/json'),
    'comparison':('reports/netlist-comparison.json','网表核验报告','application/json'),
    'validation':('reports/validation-summary.json','验收报告','application/json'),
    'bom':('bom.csv','物料表','text/csv'),
    'bundle':('tmp117-kicad.zip','下载完整项目','application/zip'),
    'firmware':('firmware-init.json','主机初始化配置','application/json'),
    'requirements':('reports/requirements-check.json','需求与电气核验','application/json'),
    'repairs':('reports/repair-history.json','自动修复记录','application/json'),
    'pcb':('tmp117_m0.kicad_pcb','KiCad 电路板','application/octet-stream'),
    'pcb_top':('pcb-top.svg','PCB 顶面','image/svg+xml'),
    'pcb_bottom':('pcb-bottom.svg','PCB 底面','image/svg+xml'),
    'drc':('reports/drc.json','DRC 报告','application/json'),
    'pcb_validation':('reports/pcb-validation.json','PCB 核验报告','application/json'),
    'pcb_parity':('reports/pcb-netlist-comparison.json','PCB 焊盘网络核验','application/json'),
}


class DesignArtifacts:
    def __init__(self, knowledge, emit=None):
        self.knowledge=knowledge
        self.emit=emit
        self.workspace=knowledge.config.get('project_id','default')
        self.database=knowledge.config_directory/'runtime/design-artifacts.sqlite3'
        self.database.parent.mkdir(parents=True,exist_ok=True)

    def _lookup(self, parent, name, **arguments):
        """Observe a logical design read once, even when it fails before the tool returns."""
        operation = self.knowledge.read_url if name == 'read_url' else self.knowledge.search
        if not self.emit:
            return operation(**arguments)
        started = time.monotonic()
        fields = {k: arguments[k] for k in ('query','part','page','strategy') if k in arguments}
        def report(receipt):
            self.emit('retrieval_result', parent_tool=parent, name=name, arguments=fields, result=receipt,
                      latency_ms=round((time.monotonic()-started)*1000,2))
        try:
            result = operation(**arguments)
        except Exception as exc:
            report({'error': type(exc).__name__})
            raise
        hits = result.get('evidence', []) if name == 'read_url' else result
        excerpts = [{**{k:h[k] for k in ('id','path','heading','page','line','retrieval') if k in h},
                     'text':str(h.get('text',''))[:240]} for h in hits]
        report({'evidence':excerpts,'cached':result.get('cached')} if name == 'read_url' else excerpts)
        return result

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.database,timeout=30)
        try:
            db.execute('CREATE TABLE IF NOT EXISTS designs (id TEXT PRIMARY KEY, workspace TEXT NOT NULL, data TEXT NOT NULL)')
            with db:yield db
        finally:db.close()

    def save(self, record):
        with self.connect() as db:
            db.execute('INSERT INTO designs VALUES (?,?,?)',(record['design_id'],self.workspace,json.dumps(record,ensure_ascii=False)))

    def get(self, design_id):
        with self.connect() as db:
            row=db.execute('SELECT data FROM designs WHERE id=? AND workspace=?',(design_id,self.workspace)).fetchone()
        if not row:raise ValueError('未找到当前项目的设计产物。')
        return json.loads(row[0])

    def file(self, design_id, key):
        record=self.get(design_id)
        entry=next((f for f in record['files'] if f['key']==key),None)
        if not entry:raise ValueError('设计文件不存在。')
        directory=Path(record['directory'])
        path=(directory/entry['relative']).resolve()
        if directory.resolve()!=directory or not path.is_relative_to(directory) or not path.is_file():
            raise ValueError('设计产物路径已改变。')
        if path.stat().st_size>20*1024*1024 or digest(path)!=entry['sha256']:
            raise ValueError('设计产物已改变，请重新生成后查看。')
        return path,entry['mime']

    def build(self, arguments, session_id=None, generate_pcb=False):
        arguments=dict(arguments);options=None
        if generate_pcb:
            options=board_options({name:arguments.pop('board_'+name) for name in ('width_mm','height_mm') if 'board_'+name in arguments})
        rules=load_rules(self.knowledge.vault/CARD)
        req=normalize(arguments,rules)
        self.knowledge.index()
        evidence=self._lookup('build_tmp117_pcb' if generate_pcb else 'build_tmp117_schematic',
                              'search_knowledge',query='TMP117',part='TMP117',path=CARD,strategy='bm25',limit=8)
        if not evidence:raise ValueError('无法检索到 TMP117 已核验设计规则，请同步知识库后重试。')
        python=ROOT/'.venv-eda/Scripts/python.exe'
        if not python.is_file():raise ValueError('EDA 环境未准备好：缺少 .venv-eda。请先按 M0 文档配置本机工具。')
        identifier=uuid4().hex
        base=Path(self.knowledge.config.get('project_directory') or self.knowledge.config_directory/'runtime')
        directory=(base/'eg-rag-designs'/identifier).resolve();directory.mkdir(parents=True,exist_ok=False)
        record={'design_id':identifier,'kind':'tmp117_design','title':f"TMP117 · {req['supply_v']:g} V · {req['i2c_speed_hz']/1000:g} kHz · {req['address']}",
                'session_id':session_id,'status':'failed','directory':str(directory),'files':[],
                'requirements':req,'evidence':evidence,
                'assumptions':['TMP117AIDRVR / WSON-6 DRV',f"主机电平和上拉电源等于 {req['supply_v']:g} V；开漏 I²C；无其他并联上拉",
                               '假设主机开漏输出支持 3 mA、VOL≤0.4 V；须用实际主机规格核实',
                               f"假设总线电容 {req['bus_capacitance_pf']:g} pF；SDA/SCL 上拉 {req['pullup_ohms']:g} Ω ±5%",
                               f"ALERT={req['alert_mode']}；阈值和极性须由主机按初始化配置写入；未烧录硬件"],
                'not_validated':['功能仿真','PCB 布局布线 / DRC','制造与实物性能']}
        if generate_pcb:
            record['kind']='tmp117_pcb';record['title']='PCB · '+record['title']
            record['assumptions'].append(f"双层矩形板 {options['width_mm']} × {options['height_mm']} mm；0.2mm线宽/间距，0.6/0.3mm过孔")
        request=directory/'request.json'
        payload={'requirements':req,'rules':rules,'evidence':evidence}
        if generate_pcb:payload['pcb']=options
        request.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
        try:
            with BUILD_LOCK:
                result=subprocess.run([str(python),str(ROOT/'scripts/design_tmp117.py'),'--request',str(request),'--out',str(directory)],
                                      cwd=ROOT,capture_output=True,timeout=540 if generate_pcb else 300)
            (directory/'build.log').write_bytes(result.stdout+b'\n'+result.stderr)
            summary=directory/'reports/validation-summary.json'
            if summary.is_file():
                checks=json.loads(summary.read_text(encoding='utf-8'))
                violations=checks.get('erc_violations',[])
                record['checks']={'passed':checks.get('passed') is True and checks.get('requirements_passed') is True and result.returncode==0,
                    'netlist_passed':checks.get('netlist_passed') is True,'erc_exit_code':checks.get('erc_exit_code'),
                    'erc_errors':sum(v.get('severity')=='error' for v in violations),
                    'erc_warnings':sum(v.get('severity')=='warning' for v in violations),'violations':violations,
                    'erc_ignored_checks':checks.get('erc_ignored_checks',[])}
                record['checks']['requirements_passed']=checks.get('requirements_passed') is True
                record['checks']['repairs_applied']=checks.get('repairs_applied',0)
                record['status']='verified' if record['checks']['passed'] else 'failed'
            if generate_pcb and (directory/'reports/pcb-validation.json').is_file():
                record['pcb']=json.loads((directory/'reports/pcb-validation.json').read_text(encoding='utf-8'))
                record.setdefault('checks',{})['pcb_passed']=record['pcb'].get('passed') is True
                if record['checks']['pcb_passed']:record['not_validated']=['功能仿真','EMC、热设计及测温精度','制造与组装验收','实物功能']
            if generate_pcb:
                pcb = record.get('pcb', {})
                if pcb.get('passed') is not True:
                    record['status'] = 'failed'
                    record.setdefault('checks', {}).update(passed=False, pcb_passed=False)
                    if pcb.get('stage_error'):
                        record['error'] = pcb['stage_error']
                    elif pcb:
                        record['error'] = (f"PCB 核验未通过。DRC 错误 {pcb.get('drc_errors', '未知')}，"
                                           f"警告 {pcb.get('drc_warnings', '未知')}，未连接 {pcb.get('unconnected_count', '未知')}。")
                    else:
                        record['error'] = 'PCB 工具未生成核验报告，请检查工程目录中的 build.log。'
            if record['status']=='failed':
                record.setdefault('error', '原理图生成或核验未通过，请查看已产生的报告。')
            if record['status']=='verified':
                from .facts import bind_project
                from ..integrations.lceda import export
                spec=json.loads((directory/'circuit.json').read_text(encoding='utf8'))
                bind_project(directory,record,spec,
                             {'status':'unresolved','reason':'本轮依据本地设计规则，未核对原厂引脚表'})
                export(spec,directory)
                with zipfile.ZipFile(directory/'tmp117-kicad.zip','w',zipfile.ZIP_DEFLATED) as archive:
                    for path in sorted(directory.rglob('*')):
                        if path.is_file() and path.name not in {'tmp117-kicad.zip','build.log'}:
                            archive.write(path,path.relative_to(directory))
            files=dict(FILES)
            if record['status']=='verified':
                files['lceda']=('LCEDA.json','嘉立创原理图','application/json')
            preview=directory/'preview.svg' if (directory/'preview.svg').is_file() else next((directory/'rendered-svg').glob('*.svg'),None)
            if preview:files['preview']=(preview.relative_to(directory).as_posix(),'原理图预览','image/svg+xml')
            for key,(relative,label,mime) in files.items():
                path=directory/relative
                if path.is_file():record['files'].append({'key':key,'relative':relative,'label':label,'mime':mime,'sha256':digest(path)})
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            record['status']='failed'
            if 'checks' in record:record['checks']['passed']=False
            record['error']='EDA 工具执行失败：'+str(exc)
        self.save(record)
        return self.public(record)

    def build_topology(self, arguments, session_id, *, simulation=False, plan=None, peer='', request='', approved=None):
        from ..integrations import lcsc
        if arguments.get('family')!='multi':
            if lcsc.requested(request):
                raise ValueError('嘉立创专业版当前只开放多器件同板设计。')
            return self._attempt(arguments,session_id,simulation=simulation,plan=plan,peer=peer,request=request)
        intent=arguments.get('intent')
        if isinstance(intent,dict) and 'version' in intent:
            from .pro_planning import candidate
            from .ir_build import build
            if simulation or plan or not candidate(request) or set(arguments)!={'family','intent'}:
                raise ValueError('需要明确的专业版新工程及完整 Circuit IR')
            if approved:
                return build(self,intent,request,session_id,approved)
            return build(self,intent,request,session_id)
        if intent is not None:
            from .pro_planning import bind,candidate
            if not candidate(request):
                raise ValueError('未请求专业版新工程')
            roles,_,_=bind(request,intent)
            if 'regulate' not in roles:
                roles.append('regulate')
        else:
            roles=None
        if simulation or plan or set(arguments)-{'family','intent'}:
            raise ValueError('多器件板仅接受原始目标，暂不支持整板仿真。')
        from .board_planner import select,catalog_roles
        from .catalog import discover
        from .board_checks import collect
        roles=roles or catalog_roles(request)
        catalog=discover(self,roles)
        if intent is not None:
            catalog['intent']=intent
        if lcsc.requested(request) or '立创商城' in request:
            catalog['quotes']=lcsc.catalog_quotes(catalog,roles,request,self.knowledge.config_directory)
            catalog['native']=lcsc.requested(request)
        selection={'catalog':catalog}
        selected=select(request,catalog,selection)
        docs,proofs,evidence=collect(self,selected)
        attempts=[]
        for index in range(3):
            state=dict(docs=docs,proofs=proofs,evidence=evidence,attempts=attempts,selection=selection)
            result=self._attempt(selected,session_id,multi=state)
            if result['status']=='verified' or index==2:
                return result
            if state.get('revision'):
                selected=state['revision']
            elif (result.get('pcb',{}).get('violations') or result.get('pcb',{}).get('unconnected_count')) and not selected.get('layout'):
                selected={**selected,'layout':1}
            else:
                return result
            if self.emit:
                self.emit('board_replanned',attempt=index+1,feedback=attempts[-1])

    def _attempt(self, arguments, session_id, *, simulation=False, plan=None, peer='', request='', multi=None):
        from .topologies import specification
        started=time.monotonic()
        spec=specification(**arguments)
        if plan:
            from .planning import plan_signal, verify_transfer
            if plan != plan_signal(plan['goal']) or plan['selected']['arguments'] != arguments:
                raise ValueError('设计约束或器件库已变化，请重新规划。')
            verify_transfer(plan['goal'], spec['calculations'])
        from .device_library import ACTIVE
        from ..tools.pin_tables import pin_proof
        if multi:
            source={'evidence':list(multi['evidence'].values())}
            proof=next(iter(multi['proofs'].values()))
        else:
            active = next(p for p in spec['components'] if p['ref'].startswith('U'))
            card = next(c for c in ACTIVE.values() if c.part==active['value'] and c.footprint==active['footprint'])
            part = card.part
            source = self._lookup('build_topology_project','read_url',url=card.source,
                query=(card.aliases[0] if card.aliases else part)+' pin functions pin configuration supply voltage',limit=6)
            proof = pin_proof(card,source['evidence'])
        if plan:
            if not any(part in ''.join(hit.get('text','').upper().split()) for hit in source['evidence']):
                raise ValueError('本轮手册片段未核实 '+part+' 具体型号，暂不生成工程。')
        if not source['evidence']:
            raise ValueError('未能读取该型号手册。')
        base=Path(self.knowledge.config.get('project_directory') or self.knowledge.config_directory/'runtime')
        identifier=uuid4().hex
        directory=(base/'eg-rag-designs'/identifier).resolve()
        directory.mkdir(parents=True,exist_ok=False)
        (directory/'request.json').write_text(json.dumps(arguments),encoding='utf8')
        with BUILD_LOCK, (directory/'build.log').open('wb') as log:
            process=subprocess.run([ROOT/'.venv-eda/Scripts/python.exe','-m','eg_rag.design.topologies',directory],
                                   cwd=ROOT,stdout=log,stderr=log,timeout=540)
        path=directory/'result.json'
        result=json.loads(path.read_text(encoding='utf8')) if path.exists() else {}
        passed=(result.get('passed') is True and result.get('pcb',{}).get('passed') is True
                and result.get('netlist_passed') is True and process.returncode==0)
        record=dict(design_id=identifier,kind='topology_pcb',family=arguments['family'],title=spec['name'],session_id=session_id,
                    status='verified' if passed else 'failed',directory=str(directory),files=[],
                    checks={k:v for k,v in result.items() if k!='pcb'},pcb=result.get('pcb',{}),
                    assumptions=[spec['drawing_notes']],requirements=spec['requirements'],evidence=source['evidence'],
                    elapsed_seconds=round(time.monotonic()-started,2),not_validated=['实物功能、热性能和制造验收'])
        if multi:
            record['title']=('Circuit IR · '+' + '.join(p['value'] for p in spec['components'] if p['ref'][0]=='U')
                             if 'ir' in multi else '多器件采集板 · '+' + '.join(arguments['modules'].values()))
            record['not_validated']=['外部主控限值、整板仿真、动态负载、热性能、制造和实物功能']
        if spec.get('blocks'):
            record.update(title='模拟信号链 · '+spec['name'],blocks=spec['blocks'],
                          calculations=spec['calculations'],
                          component_values={p['ref']:p['value'] for p in spec['components']},
                          assumptions=['理想输入源、高阻负载，使用标称阻容。分压比计入前级滤波电阻。'],
                          not_validated=['元件容差、带宽、驱动能力、实物性能与制造验收'])
        record['checks']['passed']=passed
        if passed:
            from .facts import bind_project
            bind_project(directory, record, spec, proof)
        if not passed:
            record['error'] = record['pcb'].get('stage_error') or (
                f'EDA 生成或核验未通过，退出码 {process.returncode}。详见工程内的 build.log 和 reports。')
        entries={k:v for k,v in FILES.items() if k in ('pdf','netlist','erc','comparison','validation','pcb_top','pcb_bottom','drc','pcb_parity')}
        for key,suffix in [('pcb','kicad_pcb'),('schematic','kicad_sch')]:
            entries[key]=(spec['name']+'.'+suffix, FILES[key][1], FILES[key][2])
        preview=next((directory/'rendered-svg').glob('*.svg'),None)
        if preview:entries['preview']=(preview.relative_to(directory).as_posix(),'原理图预览','image/svg+xml')
        if spec.get('blocks') or multi:
            entries['circuit']=('circuit.json','电路连接表','application/json')
            entries['bom']=FILES['bom']
        if plan:
            record['chain_plan'] = plan
            (directory/'plan.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2),encoding='utf8')
            entries['plan']=('plan.json','信号链规划','application/json')
        entries['pcb_validation']=FILES['pcb_validation']
        if simulation and passed:
            from .simulation import simulate
            try:
                report = simulate(arguments, directory)
                if plan and report['passed']:
                    verify_transfer(plan['goal'],report['measured'],measured=True)
            except (ValueError, OSError) as exc:
                report = {'passed':False, 'error':str(exc)}
            record['simulation'] = report
            (directory/'reports/simulation.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf8')
            entries.update(simulation=('reports/simulation.json','简化仿真','application/json'),
                           spice_deck=('simulation.cir','仿真电路','text/plain'),
                           waveform=('waveform.csv','仿真波形','text/csv'))
            if not report['passed']:
                record['error'] = 'CAD 核验已完成，所需简化仿真未通过。' + report.get('error','')
                record['status'] = 'failed'
        if multi and 'ir' in multi:
            if passed:
                from .ir_build import deliver
                deliver(directory,record,multi,spec,entries,BUILD_LOCK)
            else:
                entries={}
        elif multi:
            from .board_checks import audit_board
            audit=None
            if passed:
                audit, multi['revision']=audit_board(directory,arguments,multi['docs'])
                for doc in multi['docs'].values():
                    multi['evidence'].update(doc.used)
                record['evidence']=list(multi['evidence'].values())
                record['fact_sources']['manuals']={ref:multi['proofs'][port['role']] for ref,port in spec['ports'].items()}
                record['electrical']=audit
                (directory/'reports/electrical.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding='utf8')
                if audit['status']!='within_limits':
                    record.update(status='failed',error='板内电气核验未通过')
            step=dict(modules=arguments['modules'],straps=arguments['straps'],pullup=arguments['pullup'],
                      layout=arguments.get('layout',0),
                      cad_passed=passed,tracks=record['pcb'].get('tracks',0),
                      netlist_sha256=record.get('fact_sources',{}).get('netlist_sha256'),
                      violations=([c['name'] for c in audit['checks'] if not c['passed']]+audit['missing']
                                  if audit else [record['error']]),
                      adjustments=audit['adjustments'] if audit else [])
            multi['attempts'].append(step)
            record['revisions']=list(multi['attempts'])
            (directory/'revisions.json').write_text(json.dumps(record['revisions'],ensure_ascii=False,indent=2),encoding='utf8')
            if record['status']!='verified':
                entries={}
            else:
                entries.update(electrical=('reports/electrical.json','板内电气核验','application/json'),
                               revisions=('revisions.json','修订记录','application/json'))
                selection=multi['selection']
                (directory/'selection.json').write_text(json.dumps(selection,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
                record['selection']={k:v for k,v in selection.items() if k!='catalog'}
                entries['selection']=('selection.json','选型比较','application/json')
                if selection['catalog'].get('native'):
                    from ..integrations import pro
                    with BUILD_LOCK:
                        native=pro.generate(spec)
                        pro.archive(native,spec,directory)
                    record['pro']=native
                    entries.update(pro=('pro.json','专业版核验','application/json'),
                                   pro_project=('JLCEDA-Pro.zip','嘉立创专业版工程','application/zip'))
        if peer and record['status']=='verified':
            from .electrical import inspect_interface
            try:
                audit = inspect_interface(self,directory,record,source['evidence'][0],peer,request)
            except (ValueError, KeyError, IndexError, TypeError, OSError, sqlite3.Error) as exc:
                if getattr(exc,'agent_control',False):
                    raise
                audit = dict(status='unknown',checks=[],nets={},sources={},
                             missing=['接口手册读取或参数匹配失败，请核对外接器件规格'])
            audit.update(netlist_sha256=record['fact_sources']['netlist_sha256'])
            record['external_request'] = peer
            record['electrical'] = audit
            (directory/'reports/electrical.json').write_text(
                json.dumps(audit,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
            if audit['status']!='within_limits':
                record.update(status='failed',error='外部电气接口未通过核验')
                entries = {}  # retain the private audit, publish no manufacturing files
        record['elapsed_seconds'] = round(time.monotonic()-started, 2)
        violations=result.get('erc_violations',[])
        for severity in ('error','warning'):
            record['checks']['erc_'+severity+'s']=sum(v.get('severity')==severity for v in violations)
        if record['status']=='verified':
            from ..integrations.lceda import export
            export(spec,directory)
            entries['lceda']=('LCEDA.json','嘉立创原理图','application/json')
            entries['bundle']=('project.zip','下载完整项目','application/zip')
            with zipfile.ZipFile(directory/'project.zip','w',zipfile.ZIP_DEFLATED) as archive:
                for file in directory.rglob('*'):
                    if file.is_file() and file.suffix not in {'.zip','.log','.ses','.dsn'}:
                        archive.write(file,file.relative_to(directory))
        for key,(relative,label,mime) in entries.items():
            file=directory/relative
            if file.is_file():record['files'].append(dict(key=key,relative=relative,label=label,mime=mime,sha256=digest(file)))
        self.save(record)
        return self.public(record)

    @staticmethod
    def public(record):
        return {key:value for key,value in record.items() if key!='files'} | {
            'files':[{'key':f['key'],'label':f['label']} for f in record['files']]}
