"""Native provider boundaries with real saved chat, queue and Resume handling."""
import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_queue as base
from open_webui.utils.agents import output, runner
from open_webui.utils.fork_queue import finalize_cancelled_reply, held


class NativeQueueTest(unittest.IsolatedAsyncioTestCase):
    manage = base.QueueTest.manage
    enqueue = base.QueueTest.enqueue

    async def asyncSetUp(self):
        await base.QueueTest.asyncSetUp(self)
        self.metadata = {
            'chat_id': self.chat, 'message_id': 'r', 'run_id': 'original', 'initial_machine_cwd': '/work',
            'user_message': {'id': 'q', 'role': 'user', 'content': 'inspect'},
        }
        await base.ChatMessages.upsert_message('q', self.chat, self.user.id, self.metadata['user_message'])
        async with base.Chats.edit_message_output(self.chat, 'r') as reply:
            reply.update(parentId='q', content='', meta={'run_id': 'original'})
        transport = NS(user_id=self.user.id, raise_if_failed=None, start=AsyncMock(), close=AsyncMock())
        self.enterContext(patch.object(runner.MachineTransport, 'resolve', AsyncMock(return_value=transport)))
        self.enterContext(patch.object(runner, 'get_tunnel', AsyncMock(return_value=None)))
        self.enterContext(patch.object(runner, 'upload_files_to_machine', AsyncMock()))
        self.finished = self.enterContext(patch.object(runner, 'publish_chat_finished_event', AsyncMock()))
        self.events = AsyncMock()
        self.enterContext(patch.object(output, 'get_event_emitter', AsyncMock(return_value=self.events)))
        self.provider = AsyncMock()
        self.enterContext(patch.dict(runner.PROVIDERS, codex=self.provider))

    async def native(self, form=None):
        model = {'agent': {'provider': 'codex', 'machine_id': 'machine', 'model': 'test'}}
        await runner.run(self.request, form or {'messages': []}, self.user, self.metadata, model)

    async def idle(self):
        with patch.object(base.queue, 'has_active_runs', AsyncMock(return_value=False)):
            await base.queue.process_pending_internal_messages(self.request, self.chat, self.user.id, {'model_id': 'test'})

    async def stop(self):
        with self.assertRaises(asyncio.CancelledError):
            await self.native()
        self.finished.assert_not_awaited()
        self.assertFalse(await finalize_cancelled_reply(self.metadata, self.user))
        return await base.Chats.get_message_by_id_and_message_id(self.chat, 'r')

    async def test_stop_holds_partial_native_turn_until_resume(self):
        async def interrupt(transport, stream, *args):
            await stream.text('partial')
            stream.usage = {'total_tokens': 10}
            raise asyncio.CancelledError

        await self.enqueue('waiting')
        self.provider.side_effect = interrupt
        reply = await self.stop()
        await self.idle()
        self.handler.assert_not_awaited()
        self.assertTrue(reply['done'] and held(reply))
        self.assertTrue(reply['meta']['queue_cancelled'])
        self.assertTrue(reply['meta']['response_interrupted'])
        self.assertIn('response_ended_at', reply['meta'])
        self.assertEqual(reply['content'], 'partial')
        self.assertEqual(reply['output'][0]['status'], 'incomplete')
        self.assertEqual(reply['usage'], {'total_tokens': 10, 'incomplete': True})
        self.assertEqual(self.events.await_args.args[0]['type'], 'chat:runs:cancel')
        await self.manage('resume', ['waiting'])
        self.handler.assert_awaited_once()
        self.assertEqual([m['content'] for m in self.handler.await_args.args[1]['messages']], ['waiting'])

    async def test_late_stop_cannot_replace_reopened_or_completed_turn(self):
        await self.check_late_stop()

    async def test_off_still_rejects_late_native_saves(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': False}})
        await self.check_late_stop()

    async def check_late_stop(self):
        async def interrupt(*args):
            async with base.Chats.edit_message_output(self.chat, 'r') as reply:
                reply.update(done=done, content='newer', meta={'run_id': run_id}, output=[{'id': 'new'}])
            raise asyncio.CancelledError

        self.provider.side_effect = interrupt
        for done, run_id in ((False, 'new'), (True, 'original')):
            with self.subTest(done=done):
                reply = await self.stop()
                self.assertEqual(reply['content'], 'newer')
                self.assertEqual(reply['output'], [{'id': 'new'}])
                self.assertEqual(reply['meta'], {'run_id': run_id})
                self.assertEqual(reply['done'], done)
                self.events.assert_not_awaited()

    async def test_success_still_dispatches(self):
        async def complete(transport, stream, *args):
            await stream.text('answer')

        self.provider.side_effect = complete
        await self.enqueue('next')
        await self.native()
        reply = await base.Chats.get_message_by_id_and_message_id(self.chat, 'r')
        self.assertEqual(reply['output'][0]['status'], 'completed')
        self.assertTrue(reply['done'])
        self.assertFalse(held(reply))
        self.finished.assert_awaited_once()
        await self.idle()
        self.handler.assert_awaited_once()

    async def test_off_preserves_upstream_save_for_legacy_reply_without_run_id(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': False}})
        async with base.Chats.edit_message_output(self.chat, 'r') as reply:
            reply['meta'] = {}
        await self.native()
        self.finished.assert_awaited_once()

    async def test_off_keeps_legacy_stop(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': False}})
        self.provider.side_effect = asyncio.CancelledError
        await self.enqueue('next')
        reply = await self.stop()
        self.assertNotIn('queue_cancelled', reply['meta'])
        self.assertNotIn('response_interrupted', reply['meta'])
        self.assertEqual(self.events.await_args.args[0]['type'], 'chat:completion')
        await self.idle()
        self.handler.assert_awaited_once()

    async def test_fresh_native_replay_after_resume(self):
        await base.ChatMessages.upsert_message('a', self.chat, self.user.id, {
            'id': 'a', 'role': 'assistant', 'content': 'keep answer', 'parentId': 'u', 'done': True,
        })
        await base.ChatMessages.upsert_message('u', self.chat, self.user.id, {
            'id': 'u', 'role': 'user', 'content': 'keep question',
        })
        await base.ChatMessages.upsert_message('q', self.chat, self.user.id, {'parentId': 'a'})
        await base.queue.queue_user_message(self.request, self.chat, self.user, {
            'id': 'next', 'parentId': 'r', 'content': 'new instruction',
        }, 'r')
        await base.QueueTest.finish(self, content='partial', meta={'queue_cancelled': True})
        await self.manage('resume', ['next'])
        form = self.handler.await_args.args[1]
        self.assertEqual([m['content'] for m in form['messages']], ['keep question', 'keep answer', 'new instruction'])
        self.metadata.update(message_id=form['id'], user_message=form['user_message'])
        async with base.Chats.edit_message_output(self.chat, form['id']) as reply:
            reply['meta'] = {'run_id': 'original'}
        await self.native(form)
        self.assertEqual(self.provider.await_args.args[2], 'user: keep question\n\nassistant: keep answer\n\nuser: new instruction')
        self.assertEqual((await base.Chats.get_message_by_id_and_message_id(self.chat, 'r'))['content'], 'partial')

    async def test_off_keeps_stored_transcript(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        await base.ChatMessages.upsert_message('a', self.chat, self.user.id, {
            'id': 'a', 'role': 'assistant', 'content': 'partial', 'meta': {'queue_cancelled': True}, 'done': True,
        })
        self.metadata['user_message']['parentId'] = 'a'
        await self.native()
        self.assertEqual(self.provider.await_args.args[2], 'assistant: partial\n\nuser: inspect')
