"""Trusted fixed invocation of the local JLCEDA Pro desktop extension API."""
import json
import os
import re
from zipfile import ZipFile, ZIP_DEFLATED
from contextlib import contextmanager
from pathlib import Path
import subprocess

LIB = json.loads(Path(__file__).with_name('lcsc_parts.json').read_text('utf8'))


def payload(spec):
    nets={pin:n for n,pins in spec['nets'].items() for pin in pins}
    nets.update(dict.fromkeys(spec['no_connect'],''))
    parts=[]
    for i,c in enumerate(spec['components']):
        ref=c['ref']
        key='J'+str(len(c['pins'])) if ref.startswith('J') else c['value']
        binding=LIB.get(key) or spec.get('native_parts',{}).get(key)
        if not binding:
            raise ValueError('缺少专业版器件绑定 '+key)
        x,y=spec['layout'][ref]
        parts.append(dict(**binding,ref=ref,value=c["value"],x=210+340*(i%3),y=700-150*(i//3),
                          bx=round(x/.0254),by=-round(y/.0254)-(len(c['pins'])-1)*50 if ref.startswith('J') else -round(y/.0254),
                          nets={p:nets[ref+'.'+p] for p in c['pins']}))
    return dict(parts=parts)


def cli(*args):
    paths=[Path(__file__).resolve().parents[2]/'tools/lceda/app/lceda-pro.exe',
           Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'lceda-pro/lceda-pro.exe']
    exe=next((p for p in paths if p.is_file()),None)
    if not exe:
        raise ValueError('未找到嘉立创专业版 CLI')
    try:
        p=subprocess.run([str(exe),*args],capture_output=True,encoding='utf8',errors='replace',
                         timeout=210,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        result=json.loads(p.stdout)
    except (OSError,subprocess.TimeoutExpired,json.JSONDecodeError) as e:
        raise ValueError('专业版 CLI 启动或通信失败') from e
    if not result.get('ok'):
        if 'render-process-gone: oom' in str(result.get('error')):
            raise ValueError('嘉立创专业版可用内存不足，未交付工程。释放内存后请重试。')
        raise ValueError('专业版 '+str(result.get('error'))[:320])
    return result['value']


@contextmanager
def window(*args):
    session=cli('open','--headless',*args)['sessionId']
    try:
        yield session
    finally:
        cli('session','close','--session',session,'--destroy')


CREATE = """
if (!await eda.sys_Environment.isHalfOfflineMode()) throw Error('需要半离线模式');
const name = 'eg-'+Date.now();
const uid = await eda.dmt_Project.createProject(name,name,undefined,undefined,'EG Agent',undefined,EDMT_ProjectFileFormat.EPRJ3);
if(!uid)throw Error('新建工程失败');
return {name,uid};
"""


def project_file(name):
    if not re.fullmatch(r'eg-[0-9]{13}',name):
        raise ValueError('专业版工程名异常')
    path=Path.home()/'Documents/LCEDA-Pro/projects'/name/(name+'.eprj3')
    if not path.is_file():
        raise ValueError('未找到新建的本地专业版工程，请检查默认项目目录')
    return path


def search_devices(queries):
    if not 1<=len(queries)<=8 or not all(re.fullmatch('[A-Z0-9]{3,32}',q) for q in queries):
        raise ValueError('无效器件搜索词')
    with window() as session:
        return cli('invoke','--session',session,'--code-file',str(Path(__file__).with_name('pro_discover.js').resolve()),
                   '--args',json.dumps({'queries':queries}),'--timeout','90000')


def generate(spec):
    data=payload(spec)
    with window() as session:
        # A cold editor may exceed the CLI's 60 s default before it returns a project ID.
        data.update(cli('invoke','--session',session,'--code',CREATE,'--timeout','180000'))
    path=project_file(data['name'])
    with window('--path',str(path)) as session:
        return cli('invoke','--session',session,'--code-file',str(Path(__file__).with_name('pro_board.js').resolve()),
                   '--args',json.dumps(data,separators=(',',':')),'--timeout','180000')


def verify(result,spec):
    if spec.get('name')=='CircuitIR':
        expected={pin:net for net,pins in spec['nets'].items() for pin in pins}
        expected.update(dict.fromkeys(spec['no_connect'],'NC'))
        if result.get('readback')!={'原理图':expected,'PCB':expected}:
            raise ValueError('专业版原理图或 PCB 回读与 Circuit IR 不符')
    counts=sum(len(c['pins']) for c in spec['components'])
    details=result['details']
    if (result['schPins']!=counts or result['pcbPins']!=counts or result['parts']!=len(spec['components'])
            or result['route']!='completed' or not result['tracks'] or result['drc'] is not True
            or details['state']!='passed' or details['failedItems'] or details['totalCount'] or details['violations']
            or any(i['type']!='warn' for i in result['issues'])
            or not result['schDrc'] and not result['issues']):
        raise ValueError('专业版网络、自动布线或规则检查未通过，未交付。工程 '+result['name'])


def archive(result,spec,directory):
    verify(result,spec)
    folder=project_file(result['name']).parent
    wanted={'.eprj3','.esch2','.epcb2','.ecfg','.epan2'}
    files=[p for p in folder.rglob('*') if p.suffix in wanted and p.is_file()]
    if not {'.eprj3','.esch2','.epcb2'}<={p.suffix for p in files}:
        raise ValueError('本地工程文件不完整')
    with ZipFile(directory/'JLCEDA-Pro.zip','w',ZIP_DEFLATED) as z:
        for f in files:
            if f.resolve()!=f or f.stat().st_size>16000000:
                raise ValueError('工程文件类型或大小异常')
            z.write(f,f.relative_to(folder.parent))
    (directory/'pro.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
