"""Exercise the running UI's local model against its actual shared KB."""
import json
from pathlib import Path
import time
import re
import urllib.request
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]


def main():
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    def request(path,body=None):
        req=urllib.request.Request('http://127.0.0.1:8765'+path,
            data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None,
            headers={'Content-Type':'application/json'})
        with opener.open(req,timeout=30) as response:return json.load(response)
    session='local-qwen-check-'+uuid4().hex[:12]
    records=[]
    for question in ['请在知识库检索“0.8473”，回读命中的 I2C 上拉电阻原文，简要说明上升时间与阻值、电容之间的公式，并引用来源。不要生成电路。',
                     '继续刚才的 I2C 上拉公式：电阻增大时，上升时间怎样变化？请用一句话，必要时再回读。']:
        bootstrap=request('/api/bootstrap')
        if bootstrap['settings']['provider']!='local' or bootstrap['settings']['effective_model']!='qwen2.5-1.5b-instruct':
            raise RuntimeError('Select local Qwen before validation; no external request allowed')
        job=request('/api/messages',{'question':question,'session_id':session})
        for _ in range(180):
            status=request('/api/jobs/'+job['job_id'])
            if status['status'] not in {'queued','running'}:break
            time.sleep(2)
        records.append(status)
        (ROOT/'runtime/local-qwen/live-agent-validation.json').write_text(json.dumps({'session_id':session,'jobs':records},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'status':status['status'],'answer':status.get('result',{}).get('answer'),'tools':status.get('events'),'error':status.get('error')},ensure_ascii=False),flush=True)
        if status['status']!='completed':raise RuntimeError('Live Agent local validation did not complete')
    history=request('/api/sessions/'+session)
    checks={'history_persisted':len(history['messages'])>=4,
        'search_succeeded':any(e['tool']=='search_knowledge' and not e['failed'] for r in records for e in r['events']),
        'read_succeeded':any(e['tool']=='read_evidence' and not e['failed'] for r in records for e in r['events']),
        'formula_present':bool(re.search(r'0\.8473.{0,30}R.{0,20}C',records[0]['result']['answer'],re.I)),
        'followup_direction':'缩短' not in records[1]['result']['answer'] and any(w in records[1]['result']['answer'] for w in ('延长','增加','变长','成正比'))}
    (ROOT/'runtime/local-qwen/live-agent-validation.json').write_text(json.dumps({'session_id':session,'jobs':records,'checks':checks},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    if not all(checks.values()):raise RuntimeError('Live model validation failed: '+', '.join(k for k,v in checks.items() if not v))
    print(json.dumps({'session_id':session,'history_messages':len(history['messages']),'verified':'real UI endpoint, shared KB, tools and persisted two-turn history'},ensure_ascii=False))


if __name__=='__main__':main()
