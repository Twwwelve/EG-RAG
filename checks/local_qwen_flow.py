"""Local native-tool translation without importing CUDA or loading credentials."""
import json
import unittest
from eg_rag.integrations.local_qwen import completion_message,project_history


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
