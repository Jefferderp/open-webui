"""Idle queue resumes use the halted run, not a browser or a stale chat snapshot."""
import unittest

import test_queue as base
from fastapi import HTTPException
from sqlalchemy import select

from open_webui.models.chat_views import ChatViewState


class ResumeTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.QueueTest.asyncSetUp
    enqueue = base.QueueTest.enqueue
    manage = base.QueueTest.manage

    async def states(self):
        async with base.get_async_db() as db:
            rows = await db.execute(select(ChatViewState.user_id, ChatViewState.state).where(
                ChatViewState.chat_id == self.chat))
            settings = []
            for key, state in rows:
                if key.startswith('retired-queue:'):
                    self.assertRegex(key, r'^retired-queue:[0-9a-f]{64}$')
                    self.assertEqual(state, {})
                else:
                    settings.append(state)
            return settings

    async def test_queued_request_keeps_explicit_workspace_skills(self):
        import open_webui.main as main

        self.request.headers, self.request.client = {}, None
        self.request.app.state.MODELS = {'test': {'id': 'test', 'owned_by': 'openai'}}
        for name in ('get_model_info', 'check_model_access'):
            self.enterContext(base.patch.object(main, name, base.AsyncMock(return_value=None)))
        result = await main.chat_completion(self.request, {
            'chat_id': self.chat, 'parent_id': 'r', 'queue': True, 'model': 'test',
            'user_message': {'id': 'a', 'parentId': 'r', 'content': 'next'},
            'skill_ids': ['selected-skill'], 'machine_id': 'chosen-machine',
        }, self.user)
        self.assertTrue(result['queued'])
        rows = await base.ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertNotIn('selected-skill', repr((rows, await self.states())))
        await base.QueueTest.finish(self)
        self.handler.assert_awaited_once()
        self.assertEqual(self.handler.await_args.args[1]['skill_ids'], ['selected-skill'])
        self.assertEqual(self.handler.await_args.args[1].get('machine_id'), 'chosen-machine')

    async def test_queued_model_options_are_scoped_and_private(self):
        submission = {'model_id': 'chosen', 'chat_context': {'params': {
            'temperature': 0, 'model_controls': {'chosen': {'effort': 'high'}, 'other': {'tier': 'secret'}},
        }}}
        await base.queue.queue_user_message(self.request, self.chat, self.user, {
            'id': 'a', 'parentId': 'r', 'content': 'next',
        }, 'r', submission=submission)
        await base.QueueTest.finish(self)
        self.handler.assert_awaited_once()
        form = self.handler.await_args.args[1]
        self.assertEqual(form['model'], 'chosen')
        self.assertEqual(form['params'], {'temperature': 0, 'model_controls': {'chosen': {'effort': 'high'}}})
        self.assertEqual(await self.states(), [])

    async def test_machine_selection_does_not_follow_the_preceding_turn(self):
        await base.queue.queue_user_message(self.request, self.chat, self.user, {
            'id': 'a', 'parentId': 'r', 'content': 'inspect',
        }, 'r', submission={'model_id': 'chosen', 'machine_id': 'selected'})
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        await base.queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test', 'machine_id': 'previous'}, reply_id='r'
        )
        self.assertEqual(self.handler.await_args.args[1].get('machine_id'), 'selected')

    async def test_item_snapshot_does_not_inherit_the_previous_request(self):
        await base.queue.queue_user_message(self.request, self.chat, self.user, {
            'id': 'a', 'parentId': 'r', 'content': 'next',
        }, 'r', submission={'model_id': 'chosen', 'machine_id': None})
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        await base.queue.process_pending_internal_messages(self.request, self.chat, self.user.id, {
            'model_id': 'test', 'system_prompt': 'old instructions', 'variables': {'old': 'value'},
            'machine_id': 'previous', 'tool_ids': ['previous-tool'],
        }, reply_id='r')
        form = self.handler.await_args.args[1]
        self.assertEqual(form['model'], 'chosen')
        self.assertEqual(form['variables'], {})
        self.assertEqual(form['tool_ids'], [])
        self.assertNotIn('machine_id', form)
        self.assertNotIn('old instructions', repr(form['messages']))

    async def test_paused_item_has_only_its_own_snapshot(self):
        await base.queue.queue_user_message(self.request, self.chat, self.user, {
            'id': 'a', 'parentId': 'r', 'content': 'next',
        }, 'r', submission={'model_id': 'chosen', 'chat_context': {'params': {'temperature': 0}}})
        await self.manage('pause', ['a'])
        await base.QueueTest.finish(self)
        self.assertEqual(len(await self.states()), 1)
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()
        self.assertEqual(self.handler.await_args.args[1]['params'], {'temperature': 0})
        self.assertEqual(await self.states(), [])

    async def test_idle_resume_uses_private_run(self):
        await self.enqueue('a')
        await self.manage('pause', ['a'])
        self.assertEqual(await self.states(), [])
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        run = {
            'model_id': 'test', 'tool_ids': ['tool'], 'skill_ids': ['skill'], 'filter_ids': ['filter'],
            'session_id': 'secret', 'variables': {'token': 'secret'},
            'features': {'web_search': True, 'image_generation': {'model': 'img', 'key': 'secret'}},
            'chat_context': {
                'messages': [{'role': 'system', 'content': 'private prompt', 'extra': 'secret'},
                             {'role': 'user', 'content': 'secret'}],
                'params': {'temperature': 0, 'stop': ['end'], 'custom_params': {'api_key': 'secret'}},
                'chat_variables': {'key': 'secret'},
            },
        }
        await base.queue.process_pending_internal_messages(self.request, self.chat, self.user.id, run, reply_id='r')
        self.handler.assert_not_awaited()
        states = await self.states()
        self.assertEqual(len(states), 1)
        rows = await base.ChatMessages.get_messages_map_by_chat_id(self.chat)
        chat = await base.Chats.get_chat_by_id(self.chat)
        self.assertNotIn('private prompt', repr((rows, chat, self.emit.await_args_list, states)))
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()
        form = self.handler.await_args.args[1]
        self.assertEqual(form['messages'][0], {'role': 'system', 'content': 'private prompt'})
        self.assertEqual(form['params'], {'temperature': 0, 'stop': ['end']})
        for key in ('tool_ids', 'skill_ids', 'filter_ids'):
            self.assertEqual(form[key], run[key])
        self.assertEqual(form['features'], {'web_search': True, 'image_generation': {'model': 'img'}})
        self.assertNotIn('secret', repr((form, self.request.state.chat_context)))
        self.assertEqual(await self.states(), [])

    async def test_pause_before_first_prompt_preserves_run_until_resumed(self):
        await self.manage('pause', [])
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        await base.queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test', 'filter_ids': ['f']}, reply_id='r'
        )
        self.assertEqual(len(await self.states()), 1)
        await self.manage('resume', [])
        self.assertEqual(await self.states(), [])
        self.handler.assert_not_awaited()

    async def test_error_clear_forgets_run(self):
        await self.enqueue('a')
        await base.ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True, 'error': 'oops'})
        with unittest.mock.patch.object(base.queue, 'has_active_runs', base.AsyncMock(return_value=False)):
            await base.queue.process_pending_internal_messages(
                self.request, self.chat, self.user.id, {'model_id': 'test', 'filter_ids': ['f']}
            )
        self.assertEqual(len(await self.states()), 1)
        await self.manage('clear', ['a'])
        self.assertEqual(await self.states(), [])

    async def test_edit_conflict_and_attachment_only(self):
        await self.enqueue('a')
        await self.manage('edit', ['a'], message_id='a', expected_content='a', content='')
        with self.assertRaises(HTTPException) as conflict:
            await self.manage('edit', ['a'], message_id='a', expected_content='a', content='stale')
        self.assertEqual(conflict.exception.status_code, 409)
        rows = await base.ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['a']['content'], '')

    async def test_upstream_queue_activity_only(self):
        self.user.settings = base.NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': True}})
        await self.enqueue('a')
        self.emit.assert_awaited_once()
        self.assertEqual(self.emit.await_args.args[1]['data']['type'], 'chat:queue:changed')
        self.assertEqual(self.emit.await_args.kwargs['room'], 'user:owner')
