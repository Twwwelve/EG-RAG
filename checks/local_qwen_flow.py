"""Local native-tool translation without importing CUDA or loading credentials."""
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

from eg_rag.integrations.llm import api_chat
from eg_rag.integrations.local_qwen import LocalHandler, MODEL_NAME, VisibleText, completion_message, project_history


class LocalStreamingFlow(unittest.TestCase):
    def test_split_control_markers_never_enter_preview(self):
        visible = []
        stream = VisibleText(visible.append)
        for fragment in ('<thi', 'nk>隐藏正文</thi', 'nk>可见', '回复<tool_', 'call>{"x":', '3}</tool_call>'):
            stream.receive(fragment)
        stream.receive('', final=True)
        self.assertEqual(visible, ['可见', '回复', None])
        self.assertEqual(completion_message('<think>hidden</think>visible')['content'], 'visible')

    def test_local_handler_and_agent_transport_stream_mock_inference(self):
        with ThreadingHTTPServer(('127.0.0.1', 0), LocalHandler) as server:
            def complete(payload, on_delta):
                self.assertTrue(payload['stream'])
                on_delta('第一段')
                on_delta('第二段')
                return {'model': MODEL_NAME, 'usage': {'total_tokens': 12},
                        'choices': [{'finish_reason': 'stop', 'message': {'content': '第一段第二段'}}]}

            server.engine = SimpleNamespace(complete=complete)
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            previews = []
            try:
                response = api_chat([{'role': 'user', 'content': 'fixture'}],
                    {'provider': 'local', 'model': MODEL_NAME, 'api_base': f'http://127.0.0.1:{server.server_port}/v1'},
                    on_delta=previews.append)
                self.assertEqual(previews, ['第一段', '第二段'])
                self.assertEqual(response['content'], '第一段第二段')
                self.assertEqual(response['_metrics']['usage']['total_tokens'], 12)
            finally:
                server.shutdown()
                worker.join(timeout=3)


class LocalQwenFlow(unittest.TestCase):
    def test_history_projection_keeps_current_tools_and_original_record(self):
        messages=[{'role':'system','content':'rules'},{'role':'user','content':'old'},
                  {'role':'assistant','content':'address 0x2A'}, {'role':'user','content':'current'},
                  {'role':'assistant','tool_calls':[{'id':'live'}]}, {'role':'tool','tool_call_id':'live','content':'current evidence'}]
        projected=project_history(messages)
        self.assertEqual(projected[0],messages[0])
        self.assertIn('0x2A',projected[1]['content'])
        self.assertTrue(projected[1]['content'].startswith('current'))
        self.assertEqual(projected[2:],messages[4:])
        self.assertEqual(messages[3]['content'],'current')
        stale=messages[:3]+[{'role':'system','content':'old repair instruction'}]+messages[3:]
        self.assertNotIn('old repair instruction',str(project_history(stale)))

    def test_native_tool_call_and_text(self):
        message=completion_message('查资料\n<tool_call>{"name":"search_knowledge","arguments":{"query":"ADC"}}</tool_call>')
        self.assertEqual(message['content'],'查资料')
        self.assertEqual(json.loads(message['tool_calls'][0]['function']['arguments']),{'query':'ADC'})
        self.assertEqual(completion_message('普通回答'),{'role':'assistant','content':'普通回答'})

    def test_malformed_calls_do_not_become_successful_text(self):
        for raw in ['<tool_call>{}</tool_call>','<tool_call>{"name":"x","arguments":{}}','<tool_call>{"name":"x","arguments":"bad"}</tool_call>']:
            with self.assertRaises(ValueError):completion_message(raw)


if __name__=='__main__':unittest.main()
