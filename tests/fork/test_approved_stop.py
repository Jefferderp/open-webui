"""Stop while an approved tool is executing, before the model resumes."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import test_queue as base  # Configure the isolated DB before importing the application.
from open_webui.utils.fork_queue import finalize_cancelled_reply, replayable_turns
from open_webui.utils.tool_approval import pending_tool_calls


class ApprovedStopTest(unittest.IsolatedAsyncioTestCase):
    enqueue = base.QueueTest.enqueue
    manage = base.QueueTest.manage

    @classmethod
    def setUpClass(cls):
        import open_webui.main
        from open_webui.utils import middleware

        cls.middleware = middleware

    async def asyncSetUp(self):
        await base.QueueTest.asyncSetUp(self)
        self.events = AsyncMock()
        self.enterContext(patch.object(self.middleware, 'get_event_emitter_and_caller',
                                       AsyncMock(return_value=(self.events, None))))
        self.enterContext(patch.object(self.middleware, 'get_filter_functions', AsyncMock(return_value=[])))
        self.metadata = {'chat_id': self.chat, 'message_id': 'r', 'run_id': 'run', 'enabled_filter_ids': []}
        await base.ChatMessages.upsert_message('q', self.chat, self.user.id, {
            'id': 'q', 'role': 'user', 'content': 'perform action', 'childrenIds': ['r'],
        })
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {
            'parentId': 'q', 'meta': {'run_id': 'run', 'response_started_at': 1},
            'output': [{'type': 'function_call', 'call_id': 'one', 'name': 'action', 'arguments': '{}',
                        'status': 'queued', 'approved': True}],
        })

    async def stop(self, *, stale=False, started=True):
        async def interrupt(form, metadata, caller, item, history):
            if started:
                item['started_at'] = 2
            if stale:
                async with base.Chats.edit_message_output(self.chat, 'r') as saved:
                    saved['meta'] = {'run_id': 'replacement'}
            raise asyncio.CancelledError

        message = await base.Chats.get_message_by_id_and_message_id(self.chat, 'r')
        with patch.object(self.middleware, 'execute_tool_call', interrupt), self.assertRaises(asyncio.CancelledError):
            await self.middleware.resume_tool_calls(
                self.request, {'messages': [{'role': 'user', 'content': 'perform action'}]},
                self.user, {'id': 'test'}, self.metadata, message,
            )
        # Mirror the outer chat handler. It cannot repair an already-done reply.
        await finalize_cancelled_reply(self.metadata, self.user)
        return await base.ChatMessages.get_messages_map_by_chat_id(self.chat)

    async def test_stop_holds_queue_and_resume_omits_interrupted_pair(self):
        self.user.settings = base.NS(ui={'fork': {'sidebarActivity': False}})
        await self.enqueue('inspect')
        rows = await self.stop()
        await base.queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )
        self.handler.assert_not_awaited()
        reply = rows['r']
        self.assertTrue(reply['done'])
        self.assertTrue(reply['meta']['queue_cancelled'])
        self.assertNotIn('response_interrupted', reply['meta'])
        self.assertIn('response_ended_at', reply['meta'])
        self.assertEqual(reply['meta']['response_started_at'], 1)
        self.assertEqual([item['status'] for item in reply['output']], ['incomplete', 'incomplete'])
        self.assertIn('outcome is unknown', reply['output'][-1]['output'][0]['text'])
        self.events.assert_awaited_once_with({'type': 'chat:runs:cancel', 'data': {'output': reply['output']}})
        await self.manage('resume', ['inspect'])
        self.handler.assert_awaited_once()
        self.assertEqual([m['content'] for m in self.handler.await_args.args[1]['messages']], ['inspect'])

    async def test_stop_retires_remaining_approvals(self):
        async with base.Chats.edit_message_output(self.chat, 'r') as reply:
            reply['output'].extend([
                {'type': 'function_call', 'call_id': 'two', 'name': 'action', 'status': 'queued', 'approved': True},
                {'type': 'function_call', 'call_id': 'three', 'name': 'ask_user', 'status': 'pending'},
            ])
        reply = (await self.stop(started=False))['r']
        self.assertEqual(pending_tool_calls(reply['output']), [])
        self.assertTrue(reply['meta']['response_interrupted'])
        self.assertIn('not executed', reply['output'][-1]['output'][0]['text'])
        for item in reply['output'][1:3]:
            self.assertEqual(item['status'], 'rejected')
            self.assertNotIn('approved', item)

    async def test_stale_stop_does_not_complete_reused_call(self):
        reply = (await self.stop(stale=True))['r']
        self.assertFalse(reply['done'])
        self.assertEqual(reply['meta'], {'run_id': 'replacement'})
        self.assertEqual([item['status'] for item in reply['output']], ['in_progress'])
        self.events.assert_not_awaited()

    async def test_off_keeps_upstream_incomplete_result(self):
        self.user.settings = base.NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': False}})
        rows = await self.stop()
        reply = rows['r']
        self.assertTrue(reply['done'])
        self.assertEqual(reply['meta'], {'run_id': 'run', 'response_started_at': 1})
        self.assertEqual(reply['output'][-1]['status'], 'incomplete')
        self.assertEqual(replayable_turns([rows['q'], reply]), [rows['q'], reply])
