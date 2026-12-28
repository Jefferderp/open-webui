"""Run in a fresh process against the wheel (or PYTHONPATH=backend)."""
import asyncio
import gc
import os
import tempfile
import unittest
import weakref
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from uuid import uuid4

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

import open_webui.main as main
from open_webui.models.chats import Chats
from open_webui.utils import middleware


def result(title):
    return {'choices': [{'message': {'content': '{"title":"' + title + '"}'}}]}


class TitleTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.user = NS(id='owner', name='Owner', role='admin', settings=NS(ui={}))
        self.model = {'id': 'test', 'owned_by': 'openai'}
        self.request = NS(app=NS(state=NS(MODELS={'test': self.model}, redis=None)),
                          state=NS(), headers={}, client=None)
        self.emit = AsyncMock()
        self.generated = AsyncMock(side_effect=[result('Prompt'), result('Answer')])
        self.initial_done = asyncio.Event()
        self.enterContext(patch.object(middleware, 'generate_title', self.generated))
        self.enterContext(patch.object(middleware, 'get_verified_user_by_id', AsyncMock(return_value=self.user)))
        self.enterContext(patch.object(main, 'get_event_emitter', AsyncMock(return_value=self.emit)))
        self.enterContext(patch.object(middleware, 'get_event_emitter_and_caller',
                                       AsyncMock(return_value=(self.emit, None))))
        self.enterContext(patch.object(Chats, 'require_chat_creation_permission', AsyncMock()))
        for name in ('publish_event', 'emit_chat_list_event', 'get_model_info', 'check_model_access',
                     'chat_completion_handler'):
            self.enterContext(patch.object(main, name, AsyncMock(return_value=None)))
        self.enterContext(patch.object(main, 'process_chat_payload',
                                       AsyncMock(side_effect=lambda r, f, u, m, model: (f, m, [], False))))
        self.enterContext(patch.object(main, 'process_chat_response',
                                       AsyncMock(side_effect=lambda response, ctx: ctx)))

        async def initial(ctx):
            try:
                await middleware.background_tasks_handler(ctx)
            finally:
                self.initial_done.set()

        self.enterContext(patch.object(main, 'background_tasks_handler', initial))

    async def start(self, auto=True):
        self.ctx = await main.chat_completion(self.request, {
            'model': 'test', 'id': 'r', 'parent_id': None,
            'user_message': {'role': 'user', 'id': 'q', 'content': 'Question'},
            'background_tasks': {'title_generation': auto},
        }, self.user)
        self.chat = self.ctx['metadata']['chat_id']

    async def finish(self, **extra):
        await Chats.upsert_message_to_chat_by_id_and_message_id(self.chat, 'r', {
            'done': True, 'output': [{'type': 'message', 'content': [{'type': 'output_text', 'text': 'Reply'}]}],
            **extra,
        })
        await middleware.background_tasks_handler(self.ctx)

    async def test_only_primary_reply_can_refine_even_with_duplicate_models(self):
        self.request.state.internal = True
        response = await main.chat_completion(self.request, {
            'model': 'test', 'parent_id': None, 'session_id': 'session',
            'message_ids': [{'model_id': 'test', 'message_id': mid} for mid in ('r', 'second')],
            'user_message': {'role': 'user', 'id': 'q', 'content': 'Question'},
            'background_tasks': {'title_generation': True, 'follow_up_generation': False},
        }, self.user)
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.chat = response['chat_id']
        self.ctx, secondary = response['results']
        self.assertEqual(secondary['tasks'], {'follow_up_generation': False})
        await Chats.upsert_message_to_chat_by_id_and_message_id(self.chat, 'second', {
            'done': True, 'content': 'Secondary',
        })
        await middleware.background_tasks_handler({**secondary, 'tasks': {'title_generation': True}})
        self.assertEqual(self.generated.await_count, 1)
        await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer')

    async def test_initial_task_owned_until_completion(self):
        started = asyncio.Event()
        refs = []

        async def delayed(*args):
            pending = asyncio.get_running_loop().create_future()
            refs.extend((weakref.ref(asyncio.current_task()), weakref.ref(pending)))
            started.set()
            await pending
            return result('Prompt')

        self.generated.side_effect = delayed
        await self.start()
        await asyncio.wait_for(started.wait(), 3)
        gc.collect()
        self.assertIsNotNone(refs[0](), 'Initial title task was garbage collected while suspended')
        refs[1]().set_result(None)
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')
        gc.collect()
        self.assertIsNone(refs[0](), 'Completed title task still retained')

    async def test_both_features_off_restore_upstream_pending_handler(self):
        self.request.state.internal = True
        self.user.settings = NS(ui={'fork': {'twoStageTitles': False, 'enhancedQueue': False}})
        with (
            patch.object(middleware.ChatMessages, 'has_queued_message', AsyncMock(return_value=True)),
            patch('open_webui.utils.subagents.process_pending_internal_messages', AsyncMock()) as drain,
        ):
            await self.start()
            await asyncio.wait_for(self.initial_done.wait(), 3)
            drain.assert_awaited_once()

    async def test_initial_title_must_not_drain_next_turn(self):
        self.request.state.internal = True  # Exclude process_chat's separate idle-run cleanup.
        with (
            patch.object(middleware.ChatMessages, 'has_queued_message', AsyncMock(return_value=True)),
            patch('open_webui.utils.subagents.process_pending_internal_messages', AsyncMock()) as drain,
        ):
            await self.start()
            await asyncio.wait_for(self.initial_done.wait(), 3)
            drain.assert_not_awaited()
            await self.finish()
            drain.assert_awaited_once()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer')

    async def test_disable_fork_before_reply_keeps_initial_title(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        current = NS(id=self.user.id, settings=NS(ui={'fork': {'twoStageTitles': False}}))
        with patch.object(middleware, 'get_verified_user_by_id', AsyncMock(return_value=current)):
            await self.finish()
        self.generated.assert_awaited_once()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')

    async def test_truncated_answer_does_not_consume_refinement(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.ctx['assistant_message'] = {'finish_reason': 'length'}
        await self.finish()
        self.generated.assert_awaited_once()
        self.ctx['assistant_message'] = {'finish_reason': 'stop'}
        await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer')

    async def test_saved_output_excludes_details_images_and_tools(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish(output=[
            {'type': 'function_call_output', 'output': 'Private tool data'},
            {'type': 'message', 'content': [
                {'type': 'output_text', 'text': '<details>Hidden</details>Reply ![image](data:private)'},
            ]},
        ])
        self.assertEqual(self.generated.await_args.args[1]['messages'], [
            {'role': 'user', 'content': 'Question'}, {'role': 'assistant', 'content': 'Reply'},
        ])

    async def test_hidden_only_answer_cannot_bypass_content_cleanup(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish(output=[{'type': 'message', 'content': [
            {'type': 'output_text', 'text': '<details>Hidden</details>'},
        ]}])
        self.generated.assert_awaited_once()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')

    async def test_provider_errors_fall_back_and_preserve_prompt(self):
        self.generated.side_effect = RuntimeError('Provider unavailable')
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        await self.finish()
        self.assertEqual(self.generated.await_count, 2)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Question')
        self.emit.assert_awaited_once_with({'type': 'chat:title', 'data': 'Question'})

    async def test_router_uses_selected_model_and_respects_switch(self):
        self.model['owned_by'] = 'router'
        selected = {'id': 'selected', 'owned_by': 'openai'}
        with patch.object(main, 'route_chat_model', AsyncMock(return_value=selected)):
            for enabled in (True, False):
                self.initial_done.clear()
                self.generated.reset_mock()
                self.generated.side_effect = [result('Prompt'), result('Answer')]
                self.user.settings.ui = {'fork': {'twoStageTitles': enabled}}
                await self.start()
                await asyncio.wait_for(self.initial_done.wait(), 3)
                await self.finish()
                calls = [call.args[1] for call in self.generated.await_args_list]
                self.assertEqual([body['model'] for body in calls], ['selected'] * (2 if enabled else 1))
                self.assertEqual([m['content'] for m in calls[0]['messages']],
                                 ['Question'] if enabled else ['Question', ''])
                self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer' if enabled else 'Prompt')

    async def test_manual_rename_between_commit_and_event(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.emit.reset_mock()
        update = Chats.update_chat_title_by_id

        async def rename_after_commit(*args, **kwargs):
            updated = await update(*args, **kwargs)
            await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
            return updated

        with patch.object(Chats, 'update_chat_title_by_id', rename_after_commit):
            await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Mine')
        self.emit.assert_not_awaited()

    async def test_later_title_request_cannot_replace_manual_title(self):
        await self.start(auto=False)
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
        self.emit.reset_mock()
        await self.next_turn()
        self.generated.assert_not_awaited()
        self.assertNotIn('chat:title', [call.args[0]['type'] for call in self.emit.await_args_list])
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Mine')

    async def next_turn(self):
        ctx = await main.chat_completion(self.request, {
            'model': 'test', 'chat_id': self.chat, 'parent_id': 'r', 'id': 'branch',
            'user_message': {'role': 'user', 'id': 'q2', 'parentId': 'r', 'content': 'New topic'},
            'background_tasks': {'title_generation': True},
        }, self.user)
        await Chats.upsert_message_to_chat_by_id_and_message_id(self.chat, 'branch', {
            'done': True, 'content': 'Branch answer',
        })
        await middleware.background_tasks_handler(ctx)
        return ctx

    async def test_existing_branch_without_marker_keeps_upstream_title_request(self):
        await self.start(auto=False)
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        await Chats.update_chat_by_id(self.chat, {'branchPointMessageId': 'r', 'title': 'Clone of Original'})
        ctx = await self.next_turn()
        self.generated.assert_awaited_once()
        self.assertEqual(len(self.generated.await_args_list[0].args[1]['messages']), 4)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')
        await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
        self.emit.reset_mock()
        await middleware.background_tasks_handler({
            **ctx, 'metadata': {**ctx['metadata'], 'regeneration_message_id': 'branch'},
        })
        self.generated.assert_awaited_once()
        self.emit.assert_not_awaited()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Mine')

    async def test_rename_blocks_late_first_reply_and_regeneration(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
        self.emit.reset_mock()
        await self.finish()
        await Chats.upsert_message_to_chat_by_id_and_message_id(self.chat, 'retry', {
            'role': 'assistant', 'model': 'test', 'parentId': 'q', 'content': 'Again', 'done': True,
        })
        await middleware.background_tasks_handler({
            **self.ctx, 'metadata': {'chat_id': self.chat, 'message_id': 'retry', 'regeneration_message_id': 'r'},
        })
        self.generated.assert_awaited_once()
        self.emit.assert_not_awaited()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Mine')

    async def test_late_prompt_cannot_replace_final_or_emit(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(request, body, user):
            if len(body['messages']) == 1:
                started.set()
                await release.wait()
                return result('Too late')
            return result('Final')

        self.generated.side_effect = delayed
        await self.start()
        await asyncio.wait_for(started.wait(), 3)
        await self.finish()
        release.set()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Final')
        self.emit.assert_awaited_once_with({'type': 'chat:title', 'data': 'Final'})

    async def test_rename_during_refinement_even_to_same_text(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)

        async def rename(*args):
            await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
            await Chats.update_chat_by_id(self.chat, {'title': 'Prompt'})
            return result('Too late')

        self.generated.side_effect = rename
        await self.finish()
        await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')
        self.assertEqual(self.generated.await_count, 2)
        self.emit.assert_awaited_once_with({'type': 'chat:title', 'data': 'Prompt'})

    async def test_duplicate_completion_and_later_regeneration(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await asyncio.gather(self.finish(), self.finish())
        await self.finish()
        self.assertEqual(self.generated.await_count, 2)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer')

    async def test_incomplete_failed_and_different_reply_do_not_refine(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish(done=False)
        await self.finish(error={'content': 'Failed'})
        await Chats.upsert_message_to_chat_by_id_and_message_id(self.chat, 'other', {
            'role': 'assistant', 'model': 'test', 'parentId': 'q', 'content': 'Regeneration', 'done': True,
        })
        await middleware.background_tasks_handler({
            **self.ctx, 'metadata': {**self.ctx['metadata'], 'message_id': 'other'},
        })
        self.assertEqual(self.generated.await_count, 1)

    async def test_invalid_refinement_keeps_prompt_and_is_not_retried(self):
        self.generated.side_effect = [result('Prompt'), result('  ')]
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        await self.finish()
        self.assertEqual(self.generated.await_count, 2)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')

    async def test_disabled_fork_runs_upstream_once_with_placeholder(self):
        self.user.settings.ui = {'fork': {'twoStageTitles': False}}
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        self.generated.assert_awaited_once()
        self.assertEqual([m['content'] for m in self.generated.await_args.args[1]['messages']], ['Question', ''])
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')
        self.assertNotIn('auto_title', (await Chats.get_chat_metadata_by_id(self.chat)).meta)

    async def test_upstream_switches_leave_only_prompt_fallback(self):
        get_config = middleware.Config.get

        async def config(key, *args, **kwargs):
            return False if key == 'system_model.title.enable' else await get_config(key, *args, **kwargs)

        for disabled in ('request', 'account', 'model', 'server'):
            with self.subTest(disabled=disabled):
                self.initial_done.clear()
                self.user.settings.ui = {'title': {'auto': disabled != 'account'}}
                self.model['info'] = {'meta': {'capabilities': {'title_generation': disabled != 'model'}}}
                with patch.object(middleware.Config, 'get', config if disabled == 'server' else get_config):
                    await self.start(auto=disabled != 'request')
                    await asyncio.wait_for(self.initial_done.wait(), 3)
                    await self.finish()
                    self.generated.assert_not_awaited()
                    self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Question')

    async def test_temporary_chat_never_generates(self):
        for prefix in ('local:', 'temporary:'):
            await middleware.background_tasks_handler({
                'request': self.request, 'form_data': {'model': 'test', 'messages': [
                    {'role': 'user', 'content': 'Secret'}, {'role': 'assistant', 'content': 'Reply'}]},
                'metadata': {'chat_id': prefix + 'temp', 'message_id': 'r'}, 'user': self.user,
                'tasks': {'title_generation': True}, 'event_emitter': self.emit,
            })
        self.generated.assert_not_awaited()
        self.emit.assert_not_awaited()

    async def test_disabled_at_creation_cannot_be_reenabled_by_a_retry(self):
        await self.start(auto=False)
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.ctx['tasks'] = {'title_generation': True}
        await self.finish()
        self.generated.assert_not_awaited()

    async def test_manual_title_while_prompt_in_flight(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed(*args):
            started.set()
            await release.wait()
            return result('Too late')

        self.generated.side_effect = delayed
        await self.start()
        await asyncio.wait_for(started.wait(), 3)
        await Chats.update_chat_by_id(self.chat, {'title': 'Mine'})
        release.set()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Mine')
        self.assertEqual(self.generated.await_count, 1)
        self.emit.assert_not_awaited()

    async def test_prompt_then_saved_answer(self):
        await self.start()
        await asyncio.wait_for(self.initial_done.wait(), 3)
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Prompt')
        await self.finish()
        self.assertEqual(await Chats.get_chat_title_by_id(self.chat), 'Answer')
        self.assertEqual([[m['content'] for m in call.args[1]['messages']] for call in self.generated.await_args_list],
                         [['Question'], ['Question', 'Reply']])
        self.assertEqual([call.args[0]['data'] for call in self.emit.await_args_list
                          if call.args[0]['type'] == 'chat:title'], ['Prompt', 'Answer'])
