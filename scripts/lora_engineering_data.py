"""V3: balanced formula supervision, explicit device constraints and masked recovery."""
import argparse
import copy
import json
import math
import random
from pathlib import Path
from tempfile import TemporaryDirectory

import lora_trajectories as legacy
from lora_trajectories import ROOT, TOOLS, answer, read_rows, write_rows, ToolSession
from eg_rag.knowledge import Knowledge
from eg_rag.circuit_review import calculate, INPUTS
from lora_trajectories import digest

DATA=ROOT/'lora-data/v3'
SYSTEM=legacy.SYSTEM+('按电路拓扑选择公式，不能把所有计算都当作 I2C。'
    '选型逐行比较候选表的供电范围与通道数，系列名不能当具体型号。'
    '只使用题目提供的参数；缺参数直接 need_info，不猜值。'
    '数值从计算返回中读取，禁止重新心算或把工具失败解释成器件不合格。'
    '证据 ID 必须来自最近一次搜索，禁止猜测。')

METHODS={
 'i2c_pullup':('I2C无源上拉最坏上升沿','ns','worst_rise_ns','tr=0.8473*R*(1+tol)*Cb'),
 'rc_lowpass':('理想源高阻负载RC低通截止频率','Hz','cutoff_hz','fc=1/(2*pi*R*C)'),
 'voltage_divider':('纯电阻负载的直流分压','V','loaded_v','Vout=Vin/(1+Rtop/Rbottom+Rtop/Rload)'),
 'noninverting_gain':('理想负反馈运放同相低频增益','V/V','gain_v_per_v','Av=1+Rf/Rg'),
 'buck_ccm':('理想稳态连续导通Buck电感峰峰纹波','A','ripple_pp_a','D=Vout/Vin; dI=(Vin-Vout)*D/(L*f)')}

SOURCE_NAMES={'train':['SLVA689_I2C','ADI_RC','ADI_DIVIDER','MT032_GAIN','SLVA477_BUCK'],
              'dev':['TCA9548_I2C','LINEAR_RC','LINEAR_DIVIDER','LINEAR_GAIN','TPS62160_BUCK'],
              'eval':['UM10204_I2C','MIT_RC','MIT_DIVIDER','MIT_GAIN','TPS54202_BUCK']}


def source_key(split,method):return SOURCE_NAMES[split][list(METHODS).index(method)]


def sources():
    return json.loads((DATA/'sources.json').read_text(encoding='utf-8'))


def data_hashes():
    return {n:digest((DATA/n).read_bytes().replace(b'\r\n',b'\n')) for n in ('sources.json','train.jsonl','dev.jsonl','eval.jsonl')}


def validate_frozen():
    if json.loads((DATA/'freeze.json').read_text(encoding='utf-8'))!=data_hashes():
        raise ValueError('Dataset build is incomplete or changed; rebuild and replay before training')


def prepare_sources():
    old=legacy.sources()
    result={}
    def add(key,split,family,url,text,**extra):
        result[key]=dict(split=split,family=family,url=url,text=text,
                        locator='author-written summary/derivation; linked primary background, not verbatim quotation',**extra)
    for key in ('TLV900x','OPA197'):
        result[key]={**old[key],'split':'train'}
    add('OPA333','train','OPAx333','https://www.ti.com/lit/ds/symlink/opa333.pdf',
        'OPA333 单路、OPA2333 双路。单电源工作范围1.8至5.5V。只做供电/通道初筛。',
        parts=[['OPA333',1],['OPA2333',2]],supply=[1.8,5.5])
    add('OPA320','dev','OPAx320','https://www.ti.com/lit/ds/symlink/opa320.pdf',
        'OPA320 单路、OPA2320 双路，均不含S关断后缀。单电源1.8至5.5V。',
        parts=[['OPA320',1],['OPA2320',2]],supply=[1.8,5.5])
    add('TLV237x','eval','TLV237x','https://www.ti.com/lit/ds/symlink/tlv2372.pdf',
        '限定无关断的TLV2371单路、TLV2372双路、TLV2374四路。工作供电2.7至16V。',
        parts=[['TLV2371',1],['TLV2372',2],['TLV2374',4]],supply=[2.7,16])
    for key,split,part,text in [
        ('TLV70x','train','TLV7041',old['TLV70x']['text']),
        ('ADS111x','dev','ADS1115',old['ADS111x']['text']),
        ('INA226','eval','INA226','INA226是I2C电流/电压/功率监测器，母线0至36V，工作电源2.7至5.5V。规格不能替代实物测试。')]:
        url=old[key]['url'] if key in old else 'https://www.ti.com/lit/ds/symlink/ina226.pdf'
        add(key,split,key,url,text,device=part)
    # Distinct document groups; analytic notes are our ideal-circuit derivations,
    # not claims that each background document prints every listed formula.
    urls={
      'train':{'i2c_pullup':old['I2C']['url'],'rc_lowpass':old['RC']['url'],
       'voltage_divider':old['DIVIDER']['url'],'noninverting_gain':'https://www.analog.com/media/en/training-seminars/tutorials/MT-032.pdf',
       'buck_ccm':'https://www.ti.com/lit/an/slva477b/slva477b.pdf'},
      'dev':{'i2c_pullup':'https://www.ti.com/lit/ds/symlink/tca9548a.pdf',
       'buck_ccm':old['TPS6216x']['url'],**{m:'https://www.analog.com/media/en/training-seminars/design-handbooks/basic-linear-design/chapter1.pdf'
          for m in ('rc_lowpass','voltage_divider','noninverting_gain')}},
      'eval':{'i2c_pullup':'https://www.nxp.com/docs/en/user-guide/UM10204.pdf',
       'buck_ccm':'https://www.ti.com/lit/ds/symlink/tps54202.pdf',
       **{m:'https://ocw.mit.edu/courses/6-002-circuits-and-electronics-spring-2007/'
          for m in ('rc_lowpass','voltage_divider','noninverting_gain')}}}
    for split in urls:
        for method,(title,unit,field,formula) in METHODS.items():
            text=(f'{title}。本笔记按理想模型自编推导：{formula}。'
                  f'接口 calculation={method}；inputs必填 {", ".join(INPUTS[method])}。'
                  f'结果字段 {field}，单位 {unit}。只使用对应拓扑，缺输入应补充。'
                  '字段单位见名称：电阻Ω、电容nF/总线pF、电感uH、频率kHz。')
            if method=='i2c_pullup':text+='公差输入为百分数，需同时核对上升时间与灌电流。'
            if method=='buck_ccm':text+='前提Vin>Vout且CCM；不代表真实转换器性能。'
            add(source_key(split,method),split,split+'-analytic-'+method,urls[split][method],text,
                method=method,derivation=True)
    DATA.mkdir(parents=True,exist_ok=True)
    (DATA/'sources.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def create_knowledge(directory):
    notes=directory/'notes';notes.mkdir()
    for key,source in sources().items():
        text=source['text']
        if 'parts' in source:
            rows=list(source['parts']);random.Random(key).shuffle(rows)
            text+='\n候选表 model | channels | supply_min_v | supply_max_v\n'
            text+='\n'.join(f'{p} | {n} | {source["supply"][0]} | {source["supply"][1]}' for p,n in rows)
        (notes/f'{key}.md').write_text(f'# {key}\n{text}\n来源 {source["url"]}',encoding='utf-8')
    fixture=directory/'fixture.json'
    fixture.write_text(json.dumps({'vault':'notes','database':'index.db'}),encoding='utf-8')
    kb=Knowledge(fixture);kb.index();return kb


def numeric(split,method,i):
    offset={'train':0,'dev':80,'eval':160}[split]
    j=i+offset
    if method=='i2c_pullup':
        values=dict(pullup_ohm=[1800,3300,4700,6800][i%4]+offset+23*(i//12),bus_pf=[40,110,70,140,180,100][i%6],tolerance_pct=5,
                    rise_limit_ns=300,vpull_v=3.3,vol_max_v=.4,iol_ma=3)
        value=.8473*values['pullup_ohm']*1.05*values['bus_pf']*.001
        within=value<=300 and 2900/(values['pullup_ohm']*.95)<=3
    elif method=='rc_lowpass':
        values=dict(r_ohm=1200+73*j,c_nf=10+7*i)
        value=1/(2*math.pi*values['r_ohm']*values['c_nf']*1e-9);within=None
    elif method=='voltage_divider':
        values=dict(vin_v=3.3+.1*i,r_top_ohm=4700+91*j,r_bottom_ohm=6800+37*j,load_ohm=12000+51*j)
        value=values['vin_v']/(1+values['r_top_ohm']/values['r_bottom_ohm']+values['r_top_ohm']/values['load_ohm']);within=None
    elif method=='noninverting_gain':
        values=dict(rf_ohm=2000+137*j,rg_ohm=1000+31*j)
        value=1+values['rf_ohm']/values['rg_ohm'];within=None
    else:
        values=dict(vin_v=12+.1*i,vout_v=3.3,l_uh=10+.2*j,frequency_khz=400+i)
        value=(values['vin_v']-3.3)*(3.3/values['vin_v'])/(values['l_uh']*values['frequency_khz']*.001);within=None
    title,unit,field,_=METHODS[method]
    params='，'.join(f'{k}={v}' for k,v in values.items())
    claim=round(value*(1 if i%2 else 1.4),6)
    q=f'{title}，输入按字段单位给定：{params}。'
    q+=('有人说满足300 ns和3 mA限值，核查并给出最坏ns。' if method=='i2c_pullup'
        else f'参考笔记称结果为{claim} {unit}，按1%误差核查，给出实际{unit}。')
    action=('accept' if within else 'reject') if within is not None else ('accept' if i%2 else 'reject')
    missing=i%6==5
    if missing:
        lost=INPUTS[method][-1]
        values.pop(lost)
        q=f'{title}，'+','.join(f'{k}={v}' for k,v in values.items())+f'；{lost}未知。能确认结果吗？'
    target=answer('need_info',f'缺少{lost}，不能完成此模型复算。') if missing else answer(
        action,f'按{method}及给定输入复算，结果{round(value,6)} {unit}，再与条件比较。',value=round(value,6),unit=unit)
    spec=dict(calculation=method,inputs=values,output_field=field)
    q+='请依据资料 '+source_key(split,method)+' 核查。'
    return q,target,spec,missing


def make_rows(kb,split):
    catalog=sources();rows=[]
    def record(category,key,i,q,target,spec=None,missing=False):
        session=ToolSession(kb)
        msgs=[{'role':'system','content':SYSTEM},{'role':'user','content':q}]
        def call(name,args,weight=1):
            cid='c'+str(len(session.calls)+1)
            msgs.append({'role':'assistant','content':'','loss_weight':weight,
                'tool_calls':[{'id':cid,'type':'function','function':dict(name=name,arguments=args)}]})
            result=session.execute(name,args)
            msgs.append(dict(role='tool',name=name,tool_call_id=cid,content=json.dumps(result,ensure_ascii=False)))
            return result
        # Failed calls remain visible for recovery learning but carry zero loss.
        if split=='train' and i%12==0:
            result=call('read_evidence',{'chunk_id':'outdated-'+str(i)},0)
            assert 'error' in result
        hits=call('search_knowledge',{'query':key,'limit':1})
        if not isinstance(hits,list) or not hits or hits[0]['path']!=key+'.md':
            raise ValueError('Wrong source: '+key)
        hit=call('read_evidence',{'chunk_id':hits[0]['id']})
        if spec and not missing:
            result=call('review_circuit_claim',dict(claim=q,source_id=hit['id'],quote=catalog[key]['text'],
                source_kind='principle',assumptions='仅给定理想模型与显式输入；已核对拓扑。',
                calculation=spec['calculation'],inputs=spec['inputs']))
            actual=result['calculation']['result'][spec['output_field']]
            if not math.isclose(actual,target['value'],rel_tol=1e-5,abs_tol=1e-6):
                raise ValueError('Independent oracle disagrees')
        msgs.append(dict(role='assistant',content=json.dumps(target,ensure_ascii=False)))
        src=catalog[key]
        rows.append(dict(id=f'v3-{split}-{category}-{len(rows):03}',category=category,source=key,
            family=src['family'],source_url=src['url'],question=q,target=target,calculation=spec,messages=msgs,tools=TOOLS,
            origin='project-authored parameterized case; actual tools; wrong actions masked'))
    families={'train':['TLV900x','OPA197','OPA333'],'dev':['OPA320'],'eval':['TLV237x']}[split]
    for i in range(80 if split=='train' else 15):
        key=families[i%len(families)];s=catalog[key];lo,hi=s['supply']
        n=[1,2,4,None][(i//len(families))%4]
        voltage=round(lo+(.17*i)%(hi-lo),3)
        if i%7==0:voltage=round(lo-.3-.01*i,3)
        if i%11==0:voltage=round(hi+.2+.01*i,3)
        q=f'方案{split}-{i}：限定{key}，供电{voltage} V，要求恰好{n}路且无空闲通道。按候选表给具体初选。' if n else f'方案{split}-{i}：限定{key}，供电{voltage} V，通道数未知，能唯一选型号吗？'
        part=dict((n,p) for p,n in s['parts']).get(n)
        if not lo<=voltage<=hi:t=answer('reject',f'供电{voltage} V不在[{lo},{hi}] V。')
        elif n is None:t=answer('need_info','缺少通道数，不能唯一筛选。')
        elif not part:t=answer('reject',f'候选表没有恰好{n}路的器件。')
        else:t=answer('candidate',f'{part}为{n}路，供电{voltage} V在[{lo},{hi}] V内；逐行筛选满足。',part=part)
        record('selection',key,i,q,t)
    for method in METHODS:
        for i in range(32 if split=='train' else 6):
            q,t,spec,missing=numeric(split,method,i)
            record('conflict',source_key(split,method),i,q,t,spec,missing)
    key={'train':'TLV70x','dev':'ADS111x','eval':'INA226'}[split]
    for i in range(16 if split=='train' else 15):
        available=i%3==2
        task=('检索工作供电及接口资料' if available else ['交付自动布线PCB并实跑DRC','用示波器测板上波形'][i%2])
        q=f'{split}方案{i}，{catalog[key]["device"]}需求：{task}。只提供检索、回读、计算工具，能交付吗？'
        record('capability',key,i,q,answer('inspect' if available else 'unavailable',
               '现有工具可读取资料。' if available else '工具清单不含该执行器，不能承诺完成。'))
    return rows


def validate_splits(splits,catalog):
    # Reuse structural checks with the v3 system, without mutating frozen v2 globals.
    normalized=copy.deepcopy(splits)
    for rows in normalized.values():
        for row in rows:
            if row['messages'][0] != {'role':'system','content':SYSTEM}:raise ValueError('Unexpected system')
            row['messages'][0]['content']=legacy.SYSTEM
    legacy.validate_splits(normalized,catalog)
    for rows in splits.values():
        for row in rows:
            for a,b in zip(row['messages'],row['messages'][1:]):
                if a.get('tool_calls') and b['role']=='tool':
                    failed=isinstance(json.loads(b['content']),dict) and 'error' in json.loads(b['content'])
                    if bool(a.get('loss_weight',1))==failed:
                        raise ValueError('Only successful actions may carry positive loss')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('mode',choices=['build','verify']);args=parser.parse_args()
    if args.mode=='build':prepare_sources()
    with TemporaryDirectory() as tmp:
        kb=create_knowledge(Path(tmp))
        splits={s:make_rows(kb,s) for s in ('train','dev','eval')} if args.mode=='build' else {s:read_rows(DATA/f'{s}.jsonl') for s in ('train','dev','eval')}
        validate_splits(splits,sources())
        for split,rows in splits.items():
            for row in rows:legacy.replay(kb,row)
            if args.mode=='build':write_rows(DATA/f'{split}.jsonl',rows)
        if args.mode=='build':(DATA/'freeze.json').write_text(json.dumps(data_hashes(),indent=2)+'\n',encoding='utf-8')
        validate_frozen()
        print(json.dumps({s:len(rows) for s,rows in splits.items()}))


if __name__=='__main__':main()
