"""One delivery boundary for CAD, simulation and source-backed calculations.

Render typed fields from each receipt, so a dimensionally correct number from
a different stage, component or design cannot authorize an unrelated claim.
"""
import math
import re
from dataclasses import dataclass, asdict

from ..design.simulation import summary
from ..tools.calculation_inputs import FIELDS
from ..tools.circuit_review import calculate
from ..tools.answer_checks import candidate_receipt, recommendation_text


@dataclass(frozen=True)
class Fact:
    source: str
    field: str
    value: object
    unit: str = ''

    def text(self):
        value = f'{self.value:.8g}' if type(self.value) is float else str(self.value)
        return (value+' '+self.unit).strip()


# Units are schema metadata, never taken from generated text.
UNITS = {'v':'V','mv':'mV','ma':'mA','mw':'mW','pf':'pF','hz':'Hz','khz':'kHz',
         'ohms':'Ω','ohm':'Ω','ns':'ns','c':'°C','gain':'倍','ratio':'','address':''}
LABEL = {'supply_v':'供电','input_min_v':'输入下限','input_max_v':'输入上限','output_v':'输出',
         'load_ma':'负载','bus_pf':'总线电容','speed_khz':'速率','i2c_speed_hz':'速率',
         'pullup_ohms':'上拉','max_rise_ns':'最大上升时间','gain':'增益','nominal_gain':'标称增益',
         'cutoff_hz':'截止频率','load_loss_mw':'负载压差功耗','headroom_v':'输入输出压差',
         'address':'地址','feedback_ohms':'反馈电阻','ratio':'分压比','stage_gain':'级增益',
         'bus_capacitance_pf':'总线电容','rc_resistance_ohm':'等效电阻'}


def _fields(source, values):
    return [Fact(source,k,v,UNITS[k.split('_')[-1]]) for k,v in values.items()
            if k in LABEL and v is not None]


def _simulation(receipt, facts):
    if not receipt.get('passed'):
        raise ValueError('没有通过核验的仿真回执')
    expected, measured = receipt['expected'], receipt['measured']
    if set(measured)!=set(expected) or not all(
            math.isclose(measured[k],v,rel_tol=.001,abs_tol=1e-9) and math.isfinite(v)
            for k,v in expected.items()):
        raise ValueError('仿真测量与标称计算不一致')
    for key in ('requirements','expected','measured'):
        for k,v in receipt[key].items():
            if type(v) in (float,int):
                facts.append(Fact('ngspice.'+key,k,v,UNITS[k.split('_')[-1]]))
    for key,percent in receipt.get('target_error_percent',{}).items():
        req = receipt['requirements']
        target = req[key] * (req.get('ratio',1) if key=='gain' else 1)
        if not math.isclose(percent,100*(measured[key]/target-1),abs_tol=1e-8):
            raise ValueError('目标偏差与测量值不一致')
        facts.append(Fact('ngspice.target_error',key,percent,'%'))
    return summary(receipt)


def _project(board, facts, knowledge):
    source = board['fact_sources']
    manual = source['manual']
    refs = {name for name,value in board['component_values'].items() if value==manual.get('part')}
    ref = board['design_id']+'/'+source['netlist_sha256']
    if knowledge is not None:
        from ..design.chat import DesignArtifacts
        from ..integrations.kicad import digest
        store = DesignArtifacts(knowledge)
        original = store.get(board['design_id'])
        for field in ('session_id','status','component_values','pin_networks','requirements','calculations',
                      'fact_sources','checks','pcb','simulation','electrical','revisions','selection','pro','circuit_ir','admitted'):
            if board.get(field)!=original.get(field):
                raise ValueError('工程回执与留存版本不一致')
        xml,_ = store.file(board['design_id'],'netlist')
        if digest(xml)!=source['netlist_sha256']:
            raise ValueError('网表已变化')
    if not board['checks'].get('netlist_passed') or not board['checks'].get('passed'):
        raise ValueError('网表未通过核验')
    lines = [f"已生成并核验 **{board['title']}**。"]
    if board.get('family')=='circuit_ir':
        from ..design.circuit_ir import compile_spec,connections,require
        from ..integrations.pro import verify
        ir=board['circuit_ir']
        spec=compile_spec(ir,approved=board.get('admitted'))
        verify(board['pro'],spec)
        require(board['electrical']['nets']==connections(ir) and source.get('manuals')
                and board['requirements']==spec['requirements'],'交付图与电气回执不符')
        if knowledge is not None:
            import json
            receipts=[('ir',ir),('pro',board['pro']),('electrical',board['electrical'])]
            if board.get('admitted'):
                receipts.append(('admission',board['admitted']))
            for key,expected in receipts:
                file,_=store.file(board['design_id'],key)
                require(json.loads(file.read_text('utf8'))==expected,'回执已变化 '+key)
        pro=board['pro']
        lines.append(f"嘉立创专业版 {pro['name']} 已逐一核对 {pro['pcbPins']} 个引脚，"
                     f"布线 {pro['tracks']} 段，PCB DRC 通过，原理图警告 {len(pro['issues'])} 条。下方 ERC 和 DRC 来自 KiCad。")
        rails=board['electrical']['rail_sources']
        lines.append('电源域为 '+'，'.join(f"{r['net']} {r['v']:g} V（{rails[r['net']]}）" for r in ir['rails'])+'。')
        for c in board['electrical']['channels']:
            if 'gain' in c or 'ratio' in c:
                lines.append(f"{c['ref']} 将 {c['src']} 接至 {c['out']}，标称直流增益 {c.get('gain',c.get('ratio')):g}。")
            if 'pin' in c:
                lines.append(f"{c['src']} 接 {c['ref']}.{c['pin']}。")
        for mpn,entry in board.get('admitted',{}).items():
            lines.append(f"本轮接入 {mpn}，{entry['native']['package']}，引脚按[原厂手册]({entry['source']})第 {entry['pins']['page']} 页核对。")
        for o in board['selection']['purchase'].values():
            label='当日快照' if o.get('snapshot') else '商城查询'
            if o.get('reference_price'):
                label+='，详情页参考价，未核实阶梯价'
            lines.append(f"{o['mpn']}（{o['code']}）需 {o['required']} 件，按 {o['buy']} 件计 ¥{o['total']:g}，"
                         f"库存记录 {o['stock']} 件，{label} {o['checked']}，不含阻容及运费。")
    if board.get('family')=='multi':
        if board.get('selection'):
            comparison=board['selection']
            candidates=comparison['candidates']
            winner=candidates[0]
            if winner['parts']!=board['revisions'][-1]['modules']:
                raise ValueError('实际工程与候选不一致')
            if comparison.get('intent'):
                names={'regulate':'稳压','amplify':'电压跟随' if comparison['intent'].get('gain')==1 else '同相放大','sample':'模拟采样','temperature':'测温'}
                chosen=winner['parts']
                roles=comparison['intent']['blocks']
                lines.append('模型规划了'+'、'.join(names[r] for r in roles)+'。')
                if 'regulate' in chosen:
                    lines.append(f"板载 {chosen['regulate']} 提供 {winner['rail']:g} V 电源。")
                if 'sample' in chosen:
                    via='经过 '+chosen['amplify']+' 后' if 'amplify' in chosen else '直接'
                    lines.append('模拟信号'+via+'接入 '+chosen['sample']+' 的 AIN0。')
                if {'temperature','sample'}<=chosen.keys():
                    lines.append('测温和采样共用 I²C，总线地址已检查。')
            labels=dict(cost='成本',accuracy='ADC 精度',power='功耗',margin='余量')
            lines.append('共 '+str(len(candidates))+' 个可选组合，依次比较'+'、'.join(labels[k] for k in comparison['priorities'])+'。')
            table=['| ADC / 稳压器 | 参考价 USD | ADC 位数 | 参考增益误差上限 | 上拉功耗 mW | 上端余量 V |\n|---|---:|---:|---:|---:|---:|']
            purchase=comparison.get('purchase')
            if purchase:
                table[0]=table[0].replace('参考价 USD','芯片合计 CNY')
            for row in candidates[:10]:
                names=' / '.join(row['parts'][r] for r in ('sample','regulate') if r in row['parts'])
                gain=str(row['gain_error_pct'])+'%' if row['gain_error_pct'] is not None else '—'
                values=[names or '—',row.get('cost_cny',row['cost_usd']),row['bits'],gain,row['pullups_mw'],row['headroom_v']]
                table.append('| '+' | '.join(str(x) if x is not None else '—' for x in values)+' |')
            lines.append('\n'.join(table))
            if purchase:
                lines.append('首行为选中方案。立创商城芯片采购小计不含阻容、连接器及运费。')
                for o in purchase.values():
                    when='当日快照，当前库存未复核' if o.get('snapshot') else '查询记录'
                    lines.append(f"{o['mpn']}（{o['code']}）¥{o['unit']}/件，采购 {o['buy']} 件，库存 {o['stock']} 件。{when} {o['checked']}。")
            else:
                lines.append('首行为选中方案。参考价仅统计 ADC 和稳压器，按 DigiKey 美国站 100 件档快照计算。')
            lines.append('上拉功耗按两根 4.7 kΩ 同时拉低估算，最终阻值见核验结果。')
            if board.get('pro'):
                pro=board['pro']
                lines.append(f"嘉立创 EDA 专业版工程 {pro['name']} 已生成，原理图与 PCB 逐一核对 {pro['pcbPins']} 个引脚。"
                             f"自动布线 {pro['tracks']} 段，PCB DRC 通过，原理图警告 {len(pro['issues'])} 条。其余 ERC 和 DRC 数字来自 KiCad。")
            if winner['bits']:
                lines.append('ADC 增益误差按手册 3.3 V、25 °C、±2.048 V 量程的各自测试速率比较。位数表示分辨率，整板精度与功耗尚未验证。')
        if not board.get('electrical') or not source.get('manuals'):
            raise ValueError('缺少整板电气回执或手册')
        for i,step in enumerate(board['revisions'][:-1],1):
            lines.append(f"第 {i} 版未交付，"+'、'.join(step['violations'])+'。'+
                         '、'.join(step['adjustments'] or ['重新布局布线'])+'后重建。')
    audit = board.get('electrical')
    if audit:
        from ..design.electrical import describe
        if audit['status']!='within_limits' or audit['netlist_sha256']!=source['netlist_sha256']:
            raise ValueError('电气核验未通过或网表已变化')
        for fields in audit['sources'].values():
            for row in fields.values():
                if knowledge is not None and knowledge.read(row['id'])['document_hash']!=row['hash']:
                    raise ValueError('接口手册版本已变化')
        lines.append(describe(audit))
    elif board.get('kind')=='topology_pcb':
        lines.append('未绑定板外接口，尚未核验与外部器件的电气兼容性。')
    for label,field in [('设计条件','requirements'),('标称计算','calculations')]:
        items = _fields(ref+'/'+field,board[field])
        facts.extend(items)
        if items:
            lines.append(label+'为'+'，'.join(LABEL[f.field]+' '+f.text() for f in items)+'。')
    parts = []
    for name,value in board['component_values'].items():
        if name.startswith('J'):
            continue
        unit = {'R':'Ω','C':'F','L':'H'}.get(name[0],'')
        m = re.fullmatch(r'(\d+(?:\.\d+)?)([pnuµμmkM]?)(Ω|F|H)?',value)
        if m and unit:
            if m[3] and m[3]!=unit:
                raise ValueError('元件量纲与网表类型不一致 '+name)
            value,unit = m[1],m[2].replace('u','µ')+unit
        else:
            unit = ''
        part = Fact(ref,name,value,unit)
        facts.append(part)
        parts.append(f'{name} = {part.text()}')
    lines.append('网表元件值为 '+'，'.join(parts)+'。')
    manuals=source.get('manuals',{})
    if manuals:
        if set(manuals)!={name for name in board['component_values'] if name.startswith('U')}:
            raise ValueError('多器件引脚覆盖不完整')
        for name,m in manuals.items():
            if (board['component_values'][name]!=m['part'] or m['status']!='matched'
                    or any(f'{name}.{pad}' not in board['pin_networks'] for pad in m['functions'])):
                raise ValueError('器件与引脚表不符 '+name)
            ids=[m['source_id']]+([m['continuation']] if m.get('continuation') else [])
            for key in ids:
                if (not any(h['id']==key and h.get('document_hash')==m['document_hash'] for h in board['evidence'])
                        or knowledge is not None and knowledge.read(key)['document_hash']!=m['document_hash']):
                    raise ValueError('手册证据已变化 '+name)
            lines.append(name+' '+m['part']+' 引脚表 '+''.join('['+k+']' for k in ids))
    elif manual['status']=='matched':
        hit = next((h for h in board['evidence'] if h['id']==manual['source_id']
                    and h.get('document_hash')==manual['document_hash'] and h.get('page')==manual['page']),None)
        if not hit or (knowledge is not None and knowledge.read(hit['id'])['document_hash']!=manual['document_hash']):
            raise ValueError('手册版本或引脚表证据已变化')
        if not refs or any(f'{name}.{pad}' not in board['pin_networks'] for name in refs for pad in manual['functions']):
            raise ValueError('手册引脚缺少对应的工程网络')
        lines.append(f"引脚功能按 {manual['part']} 的 {manual['column']} 列核对，见手册第 {manual['page']} 页 [{hit['id']}]。")
    else:
        lines.append(manual['reason']+'。以下只说明工程接线，手册对应关系待核实。')
    pins = []
    for pin,net in sorted(board['pin_networks'].items()):
        facts.append(Fact(ref,pin,net))
        name,pad = pin.split('.')
        binding=manuals.get(name) if manuals else (manual if name in refs else None)
        role = binding.get('functions',{}).get(pad) if binding else None
        if role:
            facts.append(Fact(binding['source_id'],pin,role))
        connection = f'`{pin}` 接 `{net}`' if net!='NC' else f'{pin} 未连接'
        pins.append(connection+(f'（{role}）' if role else ''))
    lines.append('，'.join(pins)+'。')
    checks, pcb = board['checks'],board.get('pcb')
    lines.append(f"网表一致，ERC 错误 {checks['erc_errors']}，警告 {checks['erc_warnings']}。")
    if pcb:
        if not pcb.get('passed') or not pcb.get('pad_netlist_passed'):
            raise ValueError('焊盘网络未通过核验')
        lines.append(f"焊盘网络一致，DRC 错误 {pcb['drc_errors']}，警告 {pcb['drc_warnings']}，未连接 {pcb['unconnected_count']}。仅覆盖已启用规则。")
    if board.get('simulation'):
        if (board['simulation'].get('netlist_sha256')!=source['netlist_sha256'] or
                board['simulation']['requirements']!=board['requirements']):
            raise ValueError('仿真使用的网络或条件与工程不一致')
        lines.append(_simulation(board['simulation'],facts))
    if board.get('blocks') or not board['calculations']:
        lines.extend(board.get('assumptions',[]))
    lines.append('尚未验证'+'、'.join(board['not_validated'])+'。')
    return '\n\n'.join(lines)


def _calculation(review,evidence,facts,question):
    key = review['source_id']
    hit = evidence.get(key)
    if not hit or not hit.get('document_hash') or hit['document_hash']!=review['document_hash'] or not review['quote'] or review['quote'] not in hit['text']:
        raise ValueError('计算依据与本轮来源不一致')
    for case,calc in [('baseline',review['calculation']),('candidate',review.get('candidate',{}).get('calculation'))]:
        if not calc:
            continue
        if calculate(calc['method'],calc['inputs'])!=calc:
            raise ValueError('计算结果、输入或单位与复算不一致')
        origin = key+'/'+calc['method']+'/'+case
        args = [Fact(origin,k,v,FIELDS[k][1]) for k,v in calc['inputs'].items()]
        out = [Fact(origin,k,v,calc['result_units'][k]) for k,v in calc['result'].items()]
        facts.extend(args+out)
    if 'candidate' in review:
        baseline = review['calculation']
        if candidate_receipt(baseline['method'],baseline['inputs'],review['candidate']['changes'],
                             question,calculate)!=review['candidate']:
            raise ValueError('候选方案或限值方向与复算不符')
        return recommendation_text([review]).replace(f'[{key}]','') + f'\n资料仅供核对输入背景 [{key}]，候选数值由计算工具给出。'
    def display(f):
        if f.unit=='boolean':
            return '满足限值' if f.value else '不满足限值'
        scale = 1000 if f.unit=='Hz' and abs(f.value)>=1000 else 1
        unit = 'kHz' if scale==1000 else f.unit
        approx = f'{f.value/scale:.3g} {unit}'
        return f.field+' = '+f.text()+(f'（约 {approx}）' if approx!=f.text() else '')
    return ('计算条件为 '+'，'.join(f.field+' = '+f.text() for f in args)+'。'+
            '\n\n计算工具复算得到 '+'，'.join(map(display,out))+'。'+review['calculation']['scope']+
            f'\n\n本轮查阅的背景资料 [{key}]，计算值不作为手册指标。')


def verified_answer(state, draft, emit, knowledge=None, *, errors=None):
    """Use only this turn's committed receipts. Never turn a failed call into success."""
    if state.get('delivery_error') or state.get('condition_errors'):
        return draft
    facts,sections = [],[]
    try:
        for board in state.get('designs',[]):
            if board.get('fact_sources') and board.get('status')=='verified':
                if state.get('session_id') and board.get('session_id')!=state['session_id']:
                    raise ValueError('本会话与工程来源不一致')
                sections.append(_project(board,facts,knowledge))
        if not sections and state.get('simulation',{}).get('passed'):
            sections.append(_simulation(state['simulation'],facts))
        for review in state.get('reviews',[]):
            if review.get('calculation'):
                if knowledge is not None and knowledge.read(review['source_id'])['document_hash']!=review['document_hash']:
                    raise ValueError('计算引用的资料版本已变化')
                sections.append(_calculation(review,state['evidence'],facts,state['question']))
    except (KeyError,ValueError,TypeError,ZeroDivisionError,OverflowError,OSError) as exc:
        reason = str(exc) if isinstance(exc,ValueError) else '工程回执字段或单位不完整'
        emit('claim_support',stage='engineering',passed=False,findings=[reason])
        if errors is not None:
            errors.append(reason)
        return '工程事实核验未通过，暂不提供接线和数值结论。'+reason+'。'
    if not sections:
        return draft
    answer = '\n\n'.join(dict.fromkeys(sections))
    emit('claim_support',stage='engineering',passed=True,findings=[],retained=[asdict(f) for f in facts],
         draft_replaced=answer!=draft)
    return answer
