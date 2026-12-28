"""A duplicate is a transcript, not a request to retry unfinished work."""
import unittest


class CopySafety(unittest.TestCase):
    def test_non_text_or_tool_only_partial_does_not_replay_the_request(self):
        from open_webui.utils.fork_queue import replayable_turns

        user = {'role': 'user', 'id': 'u', 'content': 'old instruction'}
        for content, output in [([{'type': 'image'}], []), ('working', [{'type': 'function_call'}])]:
            reply = {'role': 'assistant', 'parentId': 'u', 'meta': {'queue_incomplete': True},
                     'content': content, 'output': output}
            with self.subTest(content=content):
                self.assertEqual(replayable_turns([user, reply]), [])

    def test_clone_of_live_partial_answer_cannot_replay_job(self):
        from open_webui.utils.fork_queue import replayable_turns, transcript_copy

        user = {'id': 'u', 'role': 'user', 'content': 'old job'}
        partial = {'id': 'r', 'role': 'assistant', 'parentId': 'u', 'content': 'working', 'done': False}
        copy = transcript_copy({'messages': [user, partial]})['messages']
        follow = {'id': 'new', 'role': 'user', 'content': 'new question', 'parentId': 'r'}
        self.assertEqual(replayable_turns([*copy, follow]), [follow])

    def test_clone_drops_statusless_internal_leaves_but_keeps_answered_reports(self):
        from open_webui.utils.fork_queue import transcript_copy
        rows = [
            {'id': 'sent', 'role': 'user', 'meta': {'internal': True, 'type': 'subagent'}, 'childrenIds': ['a']},
            {'id': 'a', 'role': 'assistant', 'parentId': 'sent', 'childrenIds': ['later', 'report']},
            {'id': 'later', 'role': 'user', 'parentId': 'a', 'meta': {'internal': True, 'type': 'timer'}},
            {'id': 'report', 'role': 'user', 'parentId': 'a', 'meta': {'internal': True, 'type': 'subagent'}},
        ]
        history = transcript_copy({'history': {'messages': {m['id']: m for m in rows}, 'currentId': 'later'}})['history']
        self.assertEqual(set(history['messages']), {'sent', 'a'})
        self.assertEqual(history['currentId'], 'a')
        self.assertEqual(history['messages']['a']['childrenIds'], [])

    def test_copy_excludes_pending_internal_reports_and_timers(self):
        from open_webui.utils.fork_queue import transcript_copy
        rows = [{'id': 'a', 'role': 'assistant', 'childrenIds': ['timer', 'subagent']}]
        for kind in ('timer', 'subagent'):
            rows.append({'id': kind, 'role': 'user', 'parentId': 'a',
                         'meta': {'internal': True, 'type': kind, 'status': 'pending'}})
        copy = transcript_copy({'history': {'messages': {m['id']: m for m in rows}}, 'messages': rows})
        self.assertEqual(list(copy['history']['messages']), ['a'])
        self.assertEqual(copy['messages'], [{'id': 'a', 'role': 'assistant', 'childrenIds': []}])

    def test_clone_removes_in_flight_approval_decisions(self):
        from open_webui.utils.fork_queue import transcript_copy
        for decision in ({'agent_resolution': {'action': 'approve'}}, {'approved': True}):
            item = {'type': 'function_call', 'status': 'queued', 'call_id': 'call', **decision}
            row = {'id': 'r', 'done': False, 'role': 'assistant', 'output': [item]}
            clone = transcript_copy({'messages': [row]})['messages'][0]
            self.assertEqual(clone['output'][0]['status'], 'incomplete')
            self.assertNotIn('agent_resolution', clone['output'][0])
            self.assertNotIn('approved', clone['output'][0])
            self.assertEqual(item['status'], 'queued')

    def test_clone_does_not_replay_interrupted_instruction_or_offer_tool_decision(self):
        from open_webui.utils.fork_queue import held, replayable_turns, transcript_copy

        completed = [{'id': 'u', 'role': 'user', 'content': 'hello'},
                     {'id': 'a', 'parentId': 'u', 'role': 'assistant', 'content': 'hi', 'done': True}]
        original = {'id': 'job', 'role': 'user', 'content': 'old instruction', 'parentId': 'a'}
        answer = {'id': 'partial', 'parentId': 'job', 'role': 'assistant', 'done': False,
                  'meta': {'run_id': 'source-run'}, 'childrenIds': ['waiting'],
                  'output': [{'type': 'function_call', 'status': 'requires_approval', 'call_id': 'tool'}]}
        pending = {'id': 'waiting', 'parentId': 'partial', 'role': 'user', 'meta': {'status': 'pending'}}
        rows = {m['id']: m for m in [*completed, original, answer, pending]}
        copy = transcript_copy({'history': {'messages': rows, 'currentId': 'partial'}})['history']['messages']
        follow = {'id': 'new', 'role': 'user', 'content': 'new question', 'parentId': 'partial'}
        self.assertEqual(replayable_turns([*copy.values(), follow]), [*completed, follow])
        self.assertFalse(held(copy['partial']))
        self.assertFalse(answer['done'])
        self.assertEqual(answer['output'][0]['status'], 'requires_approval')
        self.assertEqual(answer['childrenIds'], ['waiting'])

    def test_legacy_interrupted_pair_never_joins_next_prompt(self):
        from open_webui.utils.fork_queue import replayable_turns

        original = {'role': 'user', 'id': 'first', 'content': 'old instruction'}
        reply = {'role': 'assistant', 'id': 'second', 'parentId': 'first', 'done': True,
                 'meta': {'response_interrupted': True}}
        follow = {'id': 'new', 'role': 'user', 'content': 'new question', 'parentId': 'second'}
        self.assertEqual(replayable_turns([original, reply, follow]), [follow])
        self.assertEqual(replayable_turns([original]), [original])  # intentional regeneration
