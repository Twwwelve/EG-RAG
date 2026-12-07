"""Real local HTTP -> LangGraph -> isolated KB -> tools -> persisted history."""
import json
from pathlib import Path
import sys
from contextlib import nullcontext
from datetime import datetime

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from eg_rag.agent import run_query,conversation_history
from eg_rag.knowledge import Knowledge
from eg_rag.observability import Monitor


def main():
    results=[]
    run=ROOT/'runtime/local-qwen'/('validation-'+datetime.now().strftime('%Y%m%d-%H%M%S'))
    run.mkdir(parents=True)
    # Keep isolated public fixture traces after failures for diagnosis.
    with nullcontext(run) as tmp:
        folder=Path(tmp);(folder/'notes').mkdir()
        (folder/'notes/LOCALCHECK123.md').write_text('# LOCALCHECK123\n虚构测试器件，仅用于服务验证：供电3.3 V，七位地址0x2A。不得用于工程设计。',encoding='utf-8')
        config=folder/'fixture.json'
        config.write_text(json.dumps(dict(vault='notes',database='runtime/index.db',provider='local',
            api_base='http://127.0.0.1:8767/v1',model='qwen2.5-1.5b-instruct',api_key='',online_review_enabled=False)),encoding='utf-8')
        kb=Knowledge(config);kb.index()
        questions=['请调用知识库搜索并回读 LOCALCHECK123 的笔记，告诉我校验供电和七位地址。这是测试夹具，不是实际器件。',
                   '继续刚才的同一测试器件：它的七位地址是什么？请保留上轮上下文，必要时回读。']
        failure=None
        try:
            for question in questions:
                result=run_query(kb,question,session_id='local-service-validation')
                results.append(result)
                print(json.dumps({'answer':result.get('answer'),'evidence':len(result.get('evidence',[]))},ensure_ascii=False),flush=True)
        except Exception as exc:failure=type(exc).__name__
        history=conversation_history(Knowledge(config),'local-service-validation')
        monitor=Monitor(folder/'runtime/observability.sqlite3').dashboard()
        report={'turns':len(results),'history':history,'results':results,'monitor':monitor,
                'failure':failure,'scope':'real local inference, isolated fictional KB and persisted session; no DeepSeek calls'}
        target=ROOT/'runtime/local-qwen/validation.json'
        details=[Monitor(folder/'runtime/observability.sqlite3').run(r['run_id']) for r in results]
        tool_names={t['name'] for detail in details for t in detail['tools'] if not t['failed']}
        report['checks']={'two_turns':len(results)==2,'search_and_read':{'search_knowledge','read_evidence'}<=tool_names,
            'first_answer_values':bool(results and '3.3' in results[0]['answer'] and '0x2a' in results[0]['answer'].lower()),
            'followup_address':bool(len(results)==2 and '0x2a' in results[1]['answer'].lower()),
            'history_persisted':len(history['messages'])>=4}
        target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({'saved':str(target),'runs':monitor['summary']['runs']},ensure_ascii=False))
        if failure or not all(report['checks'].values()):raise RuntimeError('Local validation failed; inspect isolated trace')


if __name__=='__main__':main()
