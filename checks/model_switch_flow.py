"""Model switching uses isolated config and fake HTTP, never real credentials."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from eg_rag.config.settings import Configuration,effective_model
from eg_rag.tools.knowledge import Knowledge
from eg_rag.integrations.llm import api_chat
from eg_rag.agent import run_query,conversation_history


class ModelSwitchFlow(unittest.TestCase):
    def test_missing_profile_key_never_inherits_another_profile_key(self):
        config={'api_key':'another-service-secret','model':'other','active_model_profile':'default',
                'model_profiles':{'default':{'api_base':'https://original.invalid','model':'original'}}}
        selected=effective_model(config)
        self.assertNotIn('api_key',selected)
        self.assertEqual(selected['api_key_env'],'EG_RAG_API_KEY')

    def test_switch_preserves_knowledge_history_and_credentials(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{},clear=True):
            root=Path(tmp);(root/'notes').mkdir();(root/'notes/device.md').write_text('# ABC\nSupply 3.3 V')
            path=root/'fixture.json'
            path.write_text(json.dumps(dict(vault='notes',database='index.db',api_base='https://example.invalid',
                model='first',api_key='fixture-secret',provider='deepseek')))
            settings=Configuration(path)
            kb=Knowledge(path);kb.index()
            run_query(kb,'hello',session_id='same',chat=lambda m,c:{'content':'first response'})
            switched=settings.save(dict(new_profile_name='Local',provider='local',api_base='http://127.0.0.1:9999/v1',model='local-fixture',api_key=''))
            local_id=switched['active_model_profile']
            self.assertNotIn('fixture-secret',json.dumps(switched))
            self.assertEqual(switched['model_categories']['other']['model'],'first')
            self.assertEqual(switched['model_categories']['local']['profile_id'],local_id)
            self.assertNotIn('api_key',switched['model_categories']['other'])
            local=Knowledge(path)
            self.assertEqual(local.config['provider'],'local')
            self.assertEqual(local.config['api_key'],'')
            self.assertEqual(local.database,kb.database)
            self.assertTrue(local.search('ABC'))
            def reply(messages,config):
                self.assertIn('first response',str(messages))
                if messages[-1]['role']=='user':
                    return {'tool_calls':[{'id':'lookup','type':'function','function':{'name':'search_knowledge','arguments':'{"query":"ABC"}'}}]}
                hit=json.loads(messages[-1]['content'])[0]
                return {'content':'second response 3.3 V ['+hit['id']+']'}
            result=run_query(local,'ABC 供电',session_id='same',chat=reply)
            self.assertTrue(result['evidence'])
            self.assertIn('second response',str(conversation_history(local,'same')))
            settings.save({'profile_id':'default'})
            self.assertEqual(effective_model(settings.read())['api_key'],'fixture-secret')
            settings.save({'profile_id':local_id})
            self.assertEqual(effective_model(settings.read())['model'],'local-fixture')

    def test_transport_local_key_optional_and_reasoning_filtered(self):
        captured=[]
        def fake(request,**kwargs):
            captured.append((request,json.loads(request.data)))
            return io.BytesIO(b'{"choices":[{"message":{"role":"assistant","content":"ok"}}]}')
        with patch.dict('os.environ',{},clear=True),patch('eg_rag.integrations.llm.urllib.request.urlopen',fake):
            api_chat([{'role':'assistant','content':'old','reasoning_content':'private reasoning'}],
                dict(provider='local',api_base='http://localhost:9999/v1',model='local',api_key=''))
        request,body=captured[0]
        self.assertNotIn('Authorization',request.headers)
        self.assertNotIn('thinking',body)
        self.assertNotIn('reasoning_content',body['messages'][0])
        self.assertTrue(body['tools'])

    def test_endpoint_change_does_not_reuse_key(self):
        with tempfile.TemporaryDirectory() as tmp,patch.dict('os.environ',{},clear=True):
            path=Path(tmp)/'fixture.json'
            path.write_text(json.dumps(dict(vault='notes',api_base='https://one.invalid',model='one',api_key='fixture-secret')))
            settings=Configuration(path)
            settings.save(dict(api_base='https://two.invalid',model='two',provider='openai_compatible'))
            self.assertEqual(effective_model(settings.read())['api_key'],'')


if __name__=='__main__':unittest.main()
