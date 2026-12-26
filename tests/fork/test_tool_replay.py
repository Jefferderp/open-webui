import unittest


class ToolReplayTest(unittest.TestCase):
    def test_parallel_outputs_match_in_linear_work_and_keep_result_order(self):
        from open_webui.utils.misc import convert_output_to_messages

        class Result(dict):
            reads = 0

            def get(self, key, default=None):
                if key == 'call_id':
                    Result.reads += 1
                return super().get(key, default)

        ids = [str(i) for i in range(128)]
        calls = [dict(type='function_call', call_id=i, status='completed', name='test', arguments='{}')
                 for i in ids]
        outputs = [Result(type='function_call_output', call_id=i, output=[]) for i in reversed(ids[1:])]
        outputs.append(Result(type='function_call_output', call_id='orphan', output=[]))
        reply, *tools = convert_output_to_messages(calls + outputs)
        self.assertEqual([call['id'] for call in reply['tool_calls']], ids[1:])
        self.assertEqual([tool['tool_call_id'] for tool in tools], ids[:0:-1])
        self.assertLessEqual(Result.reads, 5 * len(outputs))
