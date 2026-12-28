"""Run in a fresh process against the wheel (or PYTHONPATH=backend)."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

from open_webui.internal.db import get_async_db
from open_webui.models.chats import Chat, Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.utils import subagents as queue
from open_webui.socket.main import sio


class CancellationTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        import open_webui.main as main
        from open_webui.utils import middleware

        cls.main, cls.middleware = main, middleware

    async def asyncSetUp(self):
        self.user = NS(id='owner', name='Owner', role='admin', settings=NS(ui={}))
        state = NS(MODELS={'test': {'id': 'test', 'owned_by': 'openai'}}, redis=None)
        self.request = NS(app=NS(state=state), state=NS(internal=True), headers={}, client=None)
        self.emit = AsyncMock()
        self.enterContext(patch.object(Chats, 'require_chat_creation_permission', AsyncMock()))
        for name in ('publish_event', 'emit_chat_list_event', 'get_model_info', 'check_model_access'):
            self.enterContext(patch.object(self.main, name, AsyncMock(return_value=None)))
        self.enterContext(patch.object(self.main, 'get_event_emitter', AsyncMock(return_value=self.emit)))
        self.enterContext(patch.object(self.middleware, 'get_event_emitter_and_caller',
                                       AsyncMock(return_value=(self.emit, None))))
        for name in ('get_system_oauth_token', 'get_filter_functions', 'publish_chat_finished_event',
                     'outlet_filter_handler'):
            self.enterContext(patch.object(self.middleware, name, AsyncMock(return_value=None)))
        self.enterContext(patch.object(self.middleware, 'log_model_usage'))
        self.enterContext(patch.object(queue, 'has_upcoming_reply', AsyncMock(return_value=False)))

        async def payload(request, form, user, metadata, model):
            self.chat = metadata['chat_id']
            self.run_id = metadata['run_id']
            metadata['enabled_filter_ids'] = []
            form['messages'] = [{'role': 'user', 'content': 'Question'}]
            return form, metadata, [], False

        self.enterContext(patch.object(self.main, 'process_chat_payload', payload))

    async def cancel(self, *, stream=True, during_stream=False, continued=False):
        from starlette.responses import StreamingResponse

        async def interrupt(*args):
            if continued:
                async with Chats.edit_message_output(self.chat, 'r') as reply:
                    reply.update(done=False, meta={'run_id': 'new'}, output=[{'type': 'message', 'id': 'new'}])
            self.before = await Chats.get_message_by_id_and_message_id(self.chat, 'r')
            raise asyncio.CancelledError

        async def body():
            yield b'data: {"choices":[{"delta":{"content":"Reply"}}]}\n\n'
            if during_stream:
                await interrupt()
            yield b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            yield b'data: [DONE]\n\n'

        response = StreamingResponse(body(), media_type='text/event-stream') if stream else {
            'choices': [{'message': {'content': 'Reply'}, 'finish_reason': 'stop'}],
        }
        with (
            patch.object(self.main, 'chat_completion_handler', AsyncMock(return_value=response)),
            patch.object(self.middleware, 'background_tasks_handler', interrupt),
        ):
            with self.assertRaises(asyncio.CancelledError):
                await self.main.chat_completion(self.request, {
                    'model': 'test', 'parent_id': None, 'session_id': 'session', 'id': 'r', 'stream': stream,
                    'user_message': {'role': 'user', 'id': 'q', 'content': 'Question'},
                }, self.user)
        self.cancels = [c.args[0] for c in self.emit.await_args_list if c.args[0]['type'] == 'chat:runs:cancel']
        return await ChatMessages.get_messages_map_by_chat_id(self.chat)

    async def test_background_cancel_keeps_completed_turn(self):
        from open_webui.utils.fork_queue import replayable_turns
        for stream in (True, False):
            with self.subTest(stream=stream):
                self.emit.reset_mock()
                rows = await self.cancel(stream=stream)
                self.assertTrue(self.before['done'])
                self.assertIn('response_ended_at', self.before['meta'])
                self.assertEqual(self.before['output'][0]['content'][0]['text'], 'Reply')
                self.assertEqual([m['id'] for m in replayable_turns([rows['q'], rows['r']])], ['q', 'r'])
                self.assertEqual(rows['r']['meta'], self.before['meta'])
                self.assertEqual(rows['r']['output'], self.before['output'])
                self.assertFalse(self.cancels)

    async def test_old_stream_cancel_cannot_finalize_continuation(self):
        for during_stream in (True, False):
            with self.subTest(during_stream=during_stream):
                self.emit.reset_mock()
                rows = await self.cancel(during_stream=during_stream, continued=True)
                self.assertFalse(rows['r']['done'])
                self.assertEqual(rows['r']['meta'], {'run_id': 'new'})
                self.assertEqual(rows['r']['output'], self.before['output'])
                self.assertFalse(self.cancels)

    async def test_stop_during_stream_guards_partial_reply(self):
        from open_webui.utils.fork_queue import held, replayable_turns
        rows = await self.cancel(during_stream=True)
        reply = rows['r']
        self.assertFalse(self.before['done'])
        self.assertTrue(reply['done'])
        self.assertEqual(reply['meta']['run_id'], self.run_id)
        self.assertTrue(reply['meta']['queue_cancelled'])
        self.assertTrue(reply['meta']['response_interrupted'])
        self.assertIn('response_ended_at', reply['meta'])
        self.assertEqual(reply['output'][0]['status'], 'incomplete')
        self.assertTrue(held(reply))
        self.assertEqual(replayable_turns([rows['q'], reply]), [])
        self.assertTrue(self.cancels)


class QueueTest(unittest.IsolatedAsyncioTestCase):
    def test_unsafe_stream_events_survive_synthetic_stop(self):
        from open_webui.utils.fork_queue import unsuccessful_chunk
        for reason in ('length', 'content_filter', 'error', 'cancelled', 'invalid'):
            self.assertTrue(unsuccessful_chunk({'choices': [{'finish_reason': reason}]}))
        for reason in (None, 'stop', 'tool_calls', 'function_call'):
            self.assertFalse(unsuccessful_chunk({'choices': [{'finish_reason': reason}]}))
        self.assertTrue(unsuccessful_chunk({'type': 'response.cancelled'}))
        self.assertTrue(unsuccessful_chunk({'type': 'response.completed', 'response': {'status': 'incomplete'}}))
        self.assertFalse(unsuccessful_chunk({'type': 'response.completed', 'response': {'status': 'completed'}}))

        self.assertTrue(unsuccessful_chunk({'type': 'response.completed'}))

    def test_non_stream_choice_error_and_empty_finish(self):
        from open_webui.utils.fork_queue import incomplete_non_stream
        good = {'finish_reason': 'stop', 'message': {'content': 'ok'}}
        self.assertFalse(incomplete_non_stream({'choices': [good]}))
        self.assertTrue(incomplete_non_stream({'choices': [{**good, 'error': 'failed'}]}))
        self.assertTrue(incomplete_non_stream({'choices': [{'finish_reason': 'content_filter', 'message': {}}]}))
        self.assertTrue(incomplete_non_stream({'choices': []}))

    async def test_restart_with_imported_queue_revision(self):
        from open_webui.utils.fork_queue import recover_local_queues

        await self.enqueue('first')
        async with Chats.edit_message_output(self.chat, 'r') as reply:
            reply['meta'] = {'queue_revision': '7'}
        await recover_local_queues(None)
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        self.assertEqual(rows['r']['meta']['queue_revision'], 1)
        self.assertEqual(rows['first']['meta']['status'], 'pending')
        self.handler.assert_not_awaited()

    async def test_integral_json_number_matches_browser_revision(self):
        async with Chats.edit_message_output(self.chat, 'r') as reply:
            reply['meta'] = {'queue_revision': 7.0}
        await self.manage('pause', [], expected_revision=7)
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['r']['meta']['queue_revision'], 8)

    async def test_imported_queue_revision_compare_and_increment(self):
        from fastapi import HTTPException

        for value in ('7', True, None, -1, 1.5, 2**53, [], {}):
            with self.subTest(value=value):
                async with Chats.edit_message_output(self.chat, 'r') as reply:
                    reply['meta'] = {'queue_revision': value}
                await self.manage('pause', [], expected_revision=0)
                rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
                self.assertEqual(rows['r']['meta']['queue_revision'], 1)
                with self.assertRaises(HTTPException) as stale:
                    await self.manage('pause', [], expected_revision=0)
                self.assertEqual(stale.exception.status_code, 409)

    async def test_restart_requires_explicit_resume_once(self):
        from open_webui.utils.fork_queue import recover_local_queues
        await self.enqueue('first')
        await self.enqueue('second')
        await recover_local_queues(object())  # A shared worker may still own the run.
        with patch('open_webui.env.REDIS_URL', 'redis://unavailable'):
            await recover_local_queues(None)  # Redis failed to initialize.
        with patch('open_webui.env.UVICORN_WORKERS', 2):
            await recover_local_queues(None)
        self.assertFalse((await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']['done'])
        await recover_local_queues(None)
        await recover_local_queues(None)
        msgs = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(msgs['r']['done'])
        self.assertTrue(msgs['r']['meta']['queue_paused'])
        self.assertTrue(msgs['r']['error'])
        self.assertEqual([msgs[k]['meta']['queue_position'] for k in ('first', 'second')], [1, 2])
        self.handler.assert_not_awaited()

    async def test_restart_respects_approval_and_opt_out(self):
        from open_webui.utils.fork_queue import recover_local_queues
        await self.enqueue('first')
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        await recover_local_queues(None)
        self.assertFalse((await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']['done'])
        self.user.settings = None
        async with Chats.edit_message_output(self.chat, 'r') as reply:
            reply['output'] = [{'type': 'function_call', 'id': 'tool', 'status': 'pending'}]
        await recover_local_queues(None)
        self.assertFalse((await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']['done'])

    async def test_response_activity_preserves_reply_metadata(self):
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            self.chat, 'r', {'meta': {'model_name': 'Test model', 'queue_paused': True}}
        )
        await Chats.upsert_message_to_chat_by_id_and_message_id(
            self.chat, 'r', {'meta': {'response_interrupted': False, 'response_ended_at': 34}}
        )
        reply = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']
        self.assertEqual(reply['meta'].get('model_name'), 'Test model')
        self.assertTrue(reply['meta']['queue_paused'])
        self.assertFalse(reply['meta']['response_interrupted'])

    async def asyncSetUp(self):
        self.chat = str(uuid4())
        self.user = NS(id='owner', name='Owner', role='user', archived_at=None)
        self.handler = AsyncMock()
        self.request = NS(app=NS(state=NS(redis=None, CHAT_COMPLETION_HANDLER=self.handler)), state=NS())
        async with get_async_db() as db:
            db.add(Chat(id=self.chat, user_id=self.user.id, chat={}, title='test', current_message_id='r',
                        created_at=1, updated_at=1))
            await db.commit()
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {
            'id': 'r', 'role': 'assistant', 'model': 'test', 'content': 'answer', 'done': False,
            'childrenIds': [], 'timestamp': 1,
        })
        self.emit = self.enterContext(patch.object(sio, 'emit', new_callable=AsyncMock))
        active = 'has_active_runs' if hasattr(queue, 'has_active_runs') else 'has_active_tasks'
        self.enterContext(patch.object(queue, active, AsyncMock(return_value=True)))
        self.enterContext(patch.object(queue.Users, 'get_user_by_id', AsyncMock(return_value=self.user)))
        self.enterContext(patch.object(queue, '_build_request', AsyncMock(return_value=self.request)))

    async def enqueue(self, key, user=None):
        return await queue.queue_user_message(self.request, self.chat, user or self.user, {
            'id': key, 'parentId': 'r', 'content': key, 'files': [{'id': key, 'type': 'doc'}],
        }, 'r')

    async def manage(self, action, ids, **kwargs):
        from open_webui.utils.fork_queue import QueueChange, change_queue

        reply = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']
        kwargs.setdefault('expected_revision', (reply.get('meta') or {}).get('queue_revision', 0))
        if action == 'resume':
            kwargs.setdefault('expected_done', bool(reply.get('done')))
        change = QueueChange(action=action, parent_id='r', ids=ids, **kwargs)
        return await change_queue(self.request, self.chat, change, self.user)

    async def finish(self, **fields):
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True, **fields})
        await queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )

    async def test_partial_answer_in_ordinary_chat_matches_upstream(self):
        from open_webui.utils.middleware import load_messages_from_db

        for i, row in enumerate([
            dict(id='first', role='user', content='Explain this document', childrenIds=['r']),
            dict(id='r', parentId='first', role='assistant', model='test', content='A partial answer...',
                 childrenIds=['follow'], done=True, meta={'queue_incomplete': True, 'response_interrupted': True}),
            dict(id='follow', parentId='r', role='user', content='Please finish the explanation', childrenIds=[]),
        ]):
            await ChatMessages.upsert_message(row['id'], self.chat, self.user.id, dict(timestamp=i + 1, **row))
        upstream = await load_messages_from_db(self.chat, 'follow', enhanced_queue=False)
        self.assertEqual(len(upstream), 3)
        self.assertEqual(await load_messages_from_db(self.chat, 'follow', enhanced_queue=True), upstream)

    async def test_cancelled_turn_is_not_replayed_after_manual_resume(self):
        self.user.settings = NS(ui={'fork': {'sidebarActivity': False}})
        await ChatMessages.upsert_message('old', self.chat, self.user.id, {
            'id': 'old', 'role': 'user', 'content': 'cancelled instruction', 'childrenIds': ['r'],
        })
        await self.enqueue('inspect')
        await self.finish(parentId='old', content='', meta={'queue_cancelled': True})
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        await self.manage('resume', ['inspect'])
        self.handler.assert_awaited_once()
        sent = self.handler.await_args.args[1]
        self.assertEqual([m['content'] for m in sent['messages']], ['inspect'])
        self.assertTrue(self.handler.await_args.args[0].state.strict_queue_model)
        self.assertIn('old', await ChatMessages.get_messages_map_by_chat_id(self.chat))

    async def test_identical_text_new_ids_and_simultaneous_retry(self):
        async def send(mid):
            return await queue.queue_user_message(self.request, self.chat, self.user,
                                                  {'id': mid, 'content': 'again'}, 'r')
        self.assertEqual(await asyncio.gather(send('a'), send('a')), [True, True])
        self.assertTrue(await send('b'))
        await self.finish()
        row = self.handler.await_args.args[1]['id']
        await ChatMessages.upsert_message(row, self.chat, self.user.id, {'done': True})
        await queue.process_pending_internal_messages(self.request, self.chat, self.user.id,
                                                      {'model_id': 'test'}, reply_id=row)
        self.assertEqual([call.args[1]['user_message']['content'] for call in self.handler.await_args_list],
                         ['again', 'again'])

    async def test_retired_submissions_cannot_return(self):
        from fastapi import HTTPException

        await self.enqueue('removed')
        await self.manage('remove', ['removed'], message_id='removed')
        await self.enqueue('cleared')
        await self.manage('clear', ['cleared'])
        await self.enqueue('claimed')
        await self.finish()
        self.handler.assert_awaited_once()
        for key in ('removed', 'cleared', 'claimed'):
            with self.subTest(key=key):
                with self.assertRaises(HTTPException) as exc:
                    await self.enqueue(key)
                self.assertEqual(exc.exception.status_code, 409)
        self.assertTrue(await self.enqueue('fresh'))

    async def test_retry_after_queue_opt_out_preserves_managed_item(self):
        await self.enqueue('keep')
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        before = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(await self.enqueue('keep'))
        self.assertEqual(await ChatMessages.get_messages_map_by_chat_id(self.chat), before)

    async def test_late_paused_submission_retry_after_resume(self):
        await self.manage('pause', [])
        await self.enqueue('keep')
        await self.manage('resume', ['keep'])
        with patch.object(Chats, 'has_chat_access', AsyncMock(return_value=True)):
            result = await Chats.insert_chat_turn(self.chat, self.user,
                {'id': 'keep', 'parentId': 'r', 'content': 'keep'},
                [{'message_id': 'again', 'model_id': 'test', 'meta': {}, 'modelName': 'test'}])
        self.assertTrue(result.get('queued'))
        self.assertNotIn('again', await ChatMessages.get_messages_map_by_chat_id(self.chat))

    async def test_retired_id_cannot_fall_through_to_ordinary_send(self):
        from fastapi import HTTPException

        await self.enqueue('discarded')
        await self.manage('clear', ['discarded'])
        await self.finish()
        with patch.object(Chats, 'has_chat_access', AsyncMock(return_value=True)):
            with self.assertRaises(HTTPException) as exc:
                await Chats.insert_chat_turn(self.chat, self.user,
                    {'id': 'discarded', 'parentId': 'r', 'content': 'discarded'},
                    [{'message_id': 'again', 'model_id': 'test', 'meta': {}, 'modelName': 'test'}])
            self.assertEqual(exc.exception.status_code, 409)
        self.assertEqual(set(await ChatMessages.get_messages_map_by_chat_id(self.chat)), {'r'})

    async def test_retry_does_not_dispatch_a_paused_turn(self):
        await self.manage('pause', [])
        await self.enqueue('retry')
        message = {'id': 'retry', 'parentId': 'r', 'content': 'retry'}
        with patch.object(Chats, 'has_chat_access', AsyncMock(return_value=True)):
            turn = await Chats.insert_chat_turn(self.chat, self.user, message, [{'message_id': 'dup', 'model_id': 'test', 'meta': {}, 'modelName': 'test'}])
        self.assertTrue(turn.get('queued'))
        messages = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertNotIn('dup', messages)
        self.assertEqual(messages['retry']['meta']['status'], 'pending')

    async def test_retry_does_not_move_or_overwrite_a_pending_turn(self):
        await self.enqueue('first')
        await self.enqueue('second')
        await self.manage('edit', ['first', 'second'], message_id='first', expected_content='first', content='revised')
        before = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(await self.enqueue('first'))
        after = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(after['first'], before['first'])
        self.assertEqual(after['r']['childrenIds'], before['r']['childrenIds'])

    async def test_normal_send_from_stale_client_respects_paused_reply(self):
        await self.finish()
        await self.manage('pause', [])
        message = {'id': 'stale', 'parentId': 'r', 'content': 'followup'}
        with patch.object(Chats, 'has_chat_access', AsyncMock(return_value=True)):
            turn = await Chats.insert_chat_turn(self.chat, self.user, message, [{'message_id': 'next', 'model_id': 'test', 'meta': {}, 'modelName': 'test'}])
        self.assertTrue(turn.get('queued'))
        messages = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertNotIn('next', messages)
        self.assertEqual(messages['stale']['meta']['status'], 'pending')
        self.handler.assert_not_awaited()
        await self.manage('resume', ['stale'])
        self.handler.assert_awaited_once()

    async def test_paused_user_item_is_not_a_parent(self):
        await self.enqueue('waiting')
        await self.manage('pause', ['waiting'])
        await self.finish()
        with patch.object(Chats, 'has_chat_access', AsyncMock(return_value=True)):
            with self.assertRaisesRegex(Exception, '409'):
                await Chats.insert_chat_turn(
                    self.chat, self.user, {'id': 'new', 'parentId': 'waiting', 'content': 'next'},
                    [{'message_id': 'answer', 'model_id': 'test', 'meta': {}, 'modelName': 'test'}],
                )
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertNotIn('new', rows)
        self.assertEqual(rows['waiting']['meta']['status'], 'pending')

    async def test_empty_pause_survives_completion_and_first_enqueue(self):
        await self.manage('pause', [])
        await self.finish()
        self.assertTrue(await self.enqueue('late'))
        await self.finish()
        self.handler.assert_not_awaited()
        await self.manage('resume', ['late'])
        self.handler.assert_awaited_once()

    async def test_idle_callback_between_claim_and_run_registration(self):
        await self.enqueue('first')
        await self.enqueue('second')
        await self.finish()
        first_reply = self.handler.await_args.args[1]['id']
        with patch.object(queue, 'has_active_runs', AsyncMock(return_value=False)):
            await queue.process_pending_internal_messages(self.request, self.chat, self.user.id, {'model_id': 'test'})
        self.assertEqual(self.handler.await_count, 1)
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['second']['parentId'], first_reply)

    async def test_remote_edit_invalidates_clear_and_resume(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        await self.manage('pause', ['a'])
        await self.finish()
        reviewed = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']['meta']['queue_revision']
        await self.manage('edit', ['a'], message_id='a', expected_content='a', content='edited on phone')
        for action in ('clear', 'resume'):
            with self.assertRaises(HTTPException) as stale:
                await self.manage(action, ['a'], expected_revision=reviewed)
            self.assertEqual(stale.exception.status_code, 409)
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['a']['content'], 'edited on phone')
        self.assertEqual(UUID(rows['a']['meta']['queue_revision']).version, 4)
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()

    async def test_remove_one_rejects_remote_edit_and_keeps_siblings(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        await self.enqueue('b')
        reviewed = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']['meta']['queue_revision']
        await self.manage('edit', ['a', 'b'], message_id='a', expected_content='a', content='changed')
        with self.assertRaises(HTTPException) as stale:
            await self.manage('remove', ['a', 'b'], message_id='a', expected_revision=reviewed)
        self.assertEqual(stale.exception.status_code, 409)
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        await self.manage('remove', ['a', 'b'], message_id='a')
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertNotIn('a', rows)
        self.assertEqual(rows['r']['childrenIds'], ['b'])
        self.assertEqual(rows['b']['meta']['status'], 'pending')

    async def test_remote_resume_blocks_editor_save(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        await self.manage('pause', ['a'])
        await self.manage('resume', ['a'])
        with self.assertRaises(HTTPException) as stale:
            await self.manage('edit', ['a'], message_id='a', expected_content='a', content='draft', require_paused=True)
        self.assertEqual(stale.exception.status_code, 409)
        await self.finish()
        self.assertEqual(self.handler.await_args.args[1]['user_message']['content'], 'a')

    async def test_manage_queue(self):
        for key in ['a', 'b']:
            await self.enqueue(key)
        await self.manage('reorder', ['a', 'b'], order=['b', 'a'])
        await self.manage('edit', ['b', 'a'], message_id='b', expected_content='b', content='edited')
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as stale:
            await self.manage('edit', ['b', 'a'], message_id='b', expected_content='b', content='stale')
        self.assertEqual(stale.exception.status_code, 409)
        self.assertTrue((await self.manage('pause', ['b', 'a']))['paused'])
        await self.finish()
        self.handler.assert_not_awaited()
        self.assertFalse((await self.manage('resume', ['b', 'a']))['paused'])
        self.handler.assert_awaited_once()
        sent = self.handler.await_args.args[1]['user_message']
        self.assertEqual(sent['content'], 'edited')
        self.assertEqual(sent['files'][0]['id'], 'b')

    async def test_delayed_resume_cannot_override_a_newer_pause(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        await self.manage('pause', ['a'])
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        reviewed = rows['r']['meta'].get('queue_revision', 0)
        await self.manage('resume', ['a'])
        await self.manage('pause', ['a'])
        with self.assertRaises(HTTPException) as legacy:
            await self.manage('resume', ['a'], expected_revision=None)
        self.assertEqual(legacy.exception.status_code, 409)
        with self.assertRaises(HTTPException) as stale:
            await self.manage('resume', ['a'], expected_revision=reviewed, expected_done=False)
        self.assertEqual(stale.exception.status_code, 409)
        await self.finish()
        self.handler.assert_not_awaited()
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()

    async def test_resume_in_flight_cannot_acknowledge_a_later_failure(self):
        from fastapi import HTTPException
        await self.enqueue('a')
        await self.manage('pause', ['a'])
        await self.finish(error={'content': 'failed'})
        for stale in ({'expected_done': False}, {'expected_done': None}):
            with self.assertRaises(HTTPException) as conflict:
                await self.manage('resume', ['a'], **stale)
            self.assertEqual(conflict.exception.status_code, 409)
        self.handler.assert_not_awaited()
        await self.manage('resume', ['a'], expected_done=True)
        self.handler.assert_awaited_once()

    async def test_error_pauses_until_explicit_resume(self):
        await self.enqueue('a')
        self.emit.reset_mock()
        await self.finish(error={'content': 'failed'})
        self.emit.assert_awaited_once()
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()

    async def test_failed_launch_does_not_drain_rest(self):
        await self.enqueue('a')
        await self.enqueue('b')
        self.handler.side_effect = RuntimeError('offline')
        with self.assertRaises(RuntimeError):
            await self.finish()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        failed = rows[rows['b']['parentId']]
        self.assertTrue(failed['done'])
        self.assertTrue(failed['error'])
        self.assertTrue(failed['meta']['queue_paused'])
        self.assertEqual(rows['b']['meta']['status'], 'pending')

    async def test_stop_commits_pause_before_completion_can_drain(self):
        import open_webui.main as main

        await self.enqueue('wait')

        async def stop(redis, run_id):
            # A completion callback can run during cancellation, even with success.
            await self.finish()
            return {'status': True}

        with (
            patch.object(main, 'list_run_ids_by_item_id', AsyncMock(return_value=['run'])),
            patch.object(Chats, 'filter_run_ids_by_user_id', AsyncMock(return_value=['run'])),
            patch.object(main, 'stop_run', stop),
        ):
            await main.cancel_runs_by_chat_id_endpoint(self.request, self.chat, self.user)
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        await self.manage('resume', ['wait'])
        self.handler.assert_awaited_once()

    async def stop_without_runs(self, **changes):
        import open_webui.main as main
        from open_webui.models.chat_messages import ChatMessage

        # Let the other tab commit between Stop's candidate read and its write.
        async def snapshot(chat_id):
            rows = await ChatMessages.get_messages_map_by_chat_id(chat_id)
            async with Chats._chat_transaction(chat_id) as (db, chat):
                row = await db.get(ChatMessage, f'{chat_id}-r')
                for key, value in changes.items():
                    setattr(row, key, value)
            self.before_stop = await Chats.get_message_by_id_and_message_id(chat_id, 'r')
            return rows

        self.events = AsyncMock()
        with (
            patch.object(main, 'list_run_ids_by_item_id', AsyncMock(return_value=[])),
            patch.object(main, 'get_event_emitter', AsyncMock(return_value=self.events)),
            patch.object(Chats, 'get_messages_map_by_chat_id', snapshot),
        ):
            self.stop_result = await main.cancel_runs_by_chat_id_endpoint(self.request, self.chat, self.user)
        return await Chats.get_message_by_id_and_message_id(self.chat, 'r')

    async def test_no_runs_stop_skips_stale_approval(self):
        call = {'type': 'function_call', 'status': 'pending', 'call_id': 'tool'}
        for change in (
            {'meta': {'run_id': 'next'}, 'output': [{'type': 'message', 'id': 'new'}], 'done': True},
            {'meta': {'run_id': 'next'}},
            {'done': True},
            {'output': [{**call, 'approved': True, 'status': 'queued'}]},
            {'output': [call, {'type': 'function_call_output', 'call_id': 'tool'}]},
            {'output': [{**call, 'call_id': 'replacement'}]},
            {'role': 'user'},
            {'user_id': 'other'},
        ):
            with self.subTest(change=change):
                await ChatMessages.upsert_message('r', self.chat, self.user.id, {
                    'role': 'assistant', 'done': False, 'output': [call], 'meta': {'run_id': 'first'},
                })
                reply = await self.stop_without_runs(**change)
                self.assertEqual(reply, self.before_stop)
                self.events.assert_not_awaited()
                self.assertEqual(self.stop_result['message'], 'No runs found.')

    async def test_no_runs_stop_retires_approved_sibling_only_with_waiting_decision(self):
        from open_webui.utils.tool_approval import pending_tool_calls

        approved = {'type': 'function_call', 'call_id': 'a', 'status': 'queued', 'approved': True,
                    'agent_resolution': {'action': 'approve'}}
        waiting = {'type': 'function_call', 'call_id': 'b', 'status': 'requires_approval'}
        resolved = [{**approved, 'call_id': 'old'}, {'type': 'function_call_output', 'call_id': 'old'}]
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'output': [*resolved, approved]})
        self.assertEqual(await self.stop_without_runs(), self.before_stop)
        self.events.assert_not_awaited()

        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'output': [*resolved, approved, waiting]})
        reply = await self.stop_without_runs()
        self.assertTrue(reply['done'])
        self.assertTrue(reply['meta']['queue_cancelled'])
        self.assertEqual(reply['output'], [*resolved,
            {'type': 'function_call', 'call_id': 'a', 'status': 'rejected'}, {**waiting, 'status': 'rejected'}])
        self.assertEqual(pending_tool_calls(reply['output']), [])
        self.assertEqual(self.events.await_args_list[0].args[0]['data']['output'], reply['output'])

    async def test_no_runs_stop_skips_changed_approved_sibling(self):
        approved = {'type': 'function_call', 'call_id': 'a', 'status': 'queued', 'approved': True}
        waiting = {'type': 'function_call', 'call_id': 'b', 'status': 'requires_approval'}
        for changed in ([{**approved, 'arguments': 'new'}], [{**approved, 'status': 'in_progress'}],
                        [approved, {'type': 'function_call_output', 'call_id': 'a'}]):
            with self.subTest(changed=changed):
                await ChatMessages.upsert_message('r', self.chat, self.user.id, {
                    'done': False, 'output': [approved, waiting], 'meta': {'run_id': 'first'},
                })
                reply = await self.stop_without_runs(output=[*changed, waiting])
                self.assertEqual(reply, self.before_stop)
                self.events.assert_not_awaited()
                self.assertEqual(self.stop_result['message'], 'No runs found.')

    async def test_no_runs_stop_requires_original_approval(self):
        reply = await self.stop_without_runs(output=[{'type': 'function_call', 'status': 'pending', 'id': 'new'}])
        self.assertEqual(reply, self.before_stop)
        self.events.assert_not_awaited()

    async def test_no_runs_stop_rejects_pending_approval_and_holds_queue(self):
        from open_webui.utils.fork_queue import held

        await self.enqueue('a')
        call = {'type': 'function_call', 'status': 'requires_approval', 'call_id': 'tool'}
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {
            'output': [call], 'meta': {'run_id': 'first'},
        })
        note = {'type': 'message', 'id': 'note'}
        reply = await self.stop_without_runs(output=[note, call], meta={'run_id': 'first', 'model_name': 'Test'})
        self.assertTrue(reply['done'])
        self.assertEqual(reply['output'], [note, {**call, 'status': 'rejected'}])
        self.assertEqual(reply['meta']['model_name'], 'Test')
        self.assertTrue(reply['meta']['queue_cancelled'])
        self.assertTrue(held(reply))
        self.assertEqual([c.args[0] for c in self.events.await_args_list], [
            {'type': 'chat:completion', 'data': {'done': True, 'output': reply['output']}},
            {'type': 'chat:runs:cancel'},
            {'type': 'chat:active', 'data': {'active': False}},
        ])
        await queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )
        self.handler.assert_not_awaited()
        await self.manage('resume', ['a'])
        self.handler.assert_awaited_once()

    async def test_intervention_blocks_queue(self):
        await self.enqueue('a')
        await self.finish(output=[{'type': 'function_call', 'status': 'requires_approval', 'call_id': 'tool'}])
        self.handler.assert_not_awaited()
        await self.manage('resume', ['a'])
        self.handler.assert_not_awaited()

    async def test_stale_disabled_and_nonowner_cannot_clear(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        with self.assertRaises(HTTPException) as stale:
            await self.manage('clear', [])
        self.assertEqual(stale.exception.status_code, 409)
        self.user.id = 'other'
        with self.assertRaises(HTTPException):
            await self.manage('clear', ['a'])
        self.user.id = 'owner'
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        with self.assertRaises(HTTPException):
            await self.manage('clear', ['a'])
        self.user.settings = None
        await self.manage('clear', ['a'])
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(list(rows), ['r'])
        self.assertEqual(rows['r']['childrenIds'], [])

    async def test_disabled_fork_never_converts_existing_paused_work_to_steering_or_batches(self):
        await self.enqueue('first')
        await self.enqueue('second')
        await self.manage('pause', ['first', 'second'])
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        steering = await queue.get_queued_messages(self.chat, self.user.id, 'r')
        await self.finish()
        self.handler.assert_not_awaited()
        self.assertEqual(steering, [])
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        self.assertEqual([rows[mid]['meta']['status'] for mid in ('first', 'second')], ['pending'] * 2)

    async def test_mode_change_preserves_unpaused_work_for_review(self):
        await self.enqueue('later')
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        await self.finish()
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue((rows['r'].get('meta') or {}).get('queue_paused'))
        self.user.settings = None
        await self.manage('resume', ['later'])
        self.handler.assert_awaited_once()

    async def clone_payload(self, shared):
        from copy import deepcopy
        from open_webui.routers import chats

        source = await Chats.get_chat_by_id(self.chat)
        source.chat['messages'] = deepcopy(list(source.chat['history']['messages'].values()))
        original = deepcopy(source.chat)
        with (
            patch.object(chats, 'require_chat_import_permission', AsyncMock()),
            patch.object(chats, 'publish_event', AsyncMock()),
            patch.object(Chats, 'import_chats', AsyncMock(return_value=[source])) as save,
            patch.object(Chats, 'get_chat_by_id_and_user_id', AsyncMock(return_value=source)),
            patch.object(chats.SharedChats, 'get_by_id', AsyncMock(return_value=source)),
            patch.object(Chats, 'get_chat_by_share_id', AsyncMock(return_value=source)),
            patch.object(chats, 'is_open_shared_chat', AsyncMock(return_value=True)),
        ):
            if shared:
                reader = NS(id='reader', role='user', name='Reader', settings=self.user.settings)
                await chats.clone_shared_chat_by_id(self.request, 'share', reader, db=None)
            else:
                await chats.clone_chat_by_id(self.request, chats.CloneForm(), self.chat, self.user, db=None)
        self.assertEqual(source.chat, original)
        return save.await_args.args[1][0].chat

    async def test_off_clones_drop_previously_managed_work(self):
        self.assertTrue(await self.enqueue('later'))
        await self.manage('pause', ['later'])
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        for shared in (False, True):
            with self.subTest(shared=shared):
                clone = await self.clone_payload(shared)
                rows = clone['history']['messages']
                self.assertEqual(list(rows), ['r'])
                self.assertEqual([row['id'] for row in clone['messages']], ['r'])
                self.assertEqual(rows['r']['childrenIds'], [])
                self.assertNotIn('queue_paused', rows['r']['meta'])
                self.assertTrue(rows['r']['done'])

    async def test_off_clones_keep_ordinary_upstream_queue(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False}})
        self.assertTrue(await self.enqueue('legacy'))
        for shared in (False, True):
            with self.subTest(shared=shared):
                clone = await self.clone_payload(shared)
                rows = clone['history']['messages']
                # Private clones retain upstream behavior. A shared copy must never
                # expose pending instructions, even with enhanced queuing disabled.
                if shared:
                    self.assertNotIn('legacy', rows)
                    self.assertEqual(rows['r']['childrenIds'], [])
                    self.assertNotIn('legacy', [row['id'] for row in clone['messages']])
                    continue
                self.assertEqual(rows['legacy'].get('meta'), {'status': 'pending'})
                self.assertEqual(rows['r']['childrenIds'], ['legacy'])
                self.assertFalse(rows['r']['done'])
                self.assertIn('legacy', [row['id'] for row in clone['messages']])

    async def test_upstream_queue(self):
        self.user.settings = NS(ui={'fork': {'enhancedQueue': False, 'sidebarActivity': False}})
        for key in ['a', 'b']:
            self.assertTrue(await self.enqueue(key))
        self.emit.assert_not_awaited()
        pending = await queue.get_queued_messages(self.chat, self.user.id, 'r')
        self.assertEqual({m['id'] for m in pending}, {'a', 'b'})
        self.assertEqual(pending[0]['meta'], {'status': 'pending'})
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        await queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )
        form = self.handler.await_args.args[1]
        self.assertEqual(set(form['user_message']['content'].split('\n\n')), {'a', 'b'})

    async def test_archive_pauses_even_on_success(self):
        await self.enqueue('pending')
        async with Chats._chat_transaction(self.chat) as (_, chat):
            chat.archived = True
        await self.finish()
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        self.assertEqual(rows['pending']['meta']['status'], 'pending')
        with self.assertRaisesRegex(Exception, '409'):
            await self.manage('resume', ['pending'])

    async def test_inactive_branch_cannot_claim_turn(self):
        await self.enqueue('pending')
        await ChatMessages.upsert_message('other', self.chat, self.user.id, {
            'id': 'other', 'role': 'assistant', 'done': True, 'content': 'alternate', 'timestamp': 2,
        })
        async with Chats._chat_transaction(self.chat) as (_, chat):
            chat.current_message_id = 'other'
        await self.finish()
        with patch.object(queue, 'has_active_runs', AsyncMock(return_value=False)):
            await queue.process_pending_internal_messages(self.request, self.chat, self.user.id, {'model_id': 'test'})
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertTrue(rows['r']['meta']['queue_paused'])
        self.assertEqual(rows['pending']['parentId'], 'r')

    async def test_fifo_and_duplicate_completion(self):
        for key in ['z', 'a', 'b']:
            self.assertTrue(await self.enqueue(key))
        reply = 'r'
        for index, key in enumerate(['z', 'a', 'b']):
            await ChatMessages.upsert_message(reply, self.chat, self.user.id, {'done': True})
            async def finish():
                await queue.process_pending_internal_messages(
                    self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id=reply
                )
            await asyncio.gather(finish(), finish())
            self.assertEqual(self.handler.await_count, index + 1)
            form = self.handler.await_args.args[1]
            self.assertEqual(form['user_message']['content'], key)
            self.assertEqual(form['user_message']['files'], [{'id': key, 'type': 'doc'}])
            self.assertEqual(form['parent_id'], reply)
            reply = form['id']
            rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
            self.assertEqual(rows[reply]['childrenIds'], ['z', 'a', 'b'][index + 1:])

    async def test_reload_follows_turn_dispatch(self):
        await self.enqueue('next')
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True})
        self.emit.reset_mock()
        notifications = []
        self.emit.side_effect = lambda *a, **kw: notifications.append(self.handler.await_count)
        await queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )
        self.assertEqual(notifications, [1])

    async def test_legacy_delete_cannot_discard_a_newer_queue_edit(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from open_webui.routers import chats as routes

        await self.enqueue('a')
        await self.enqueue('b')
        # Freeze the route's permission snapshot before the second browser edits.
        stale = await Chats.get_chat_by_id(self.chat)
        await self.manage('edit', ['a', 'b'], message_id='a', expected_content='a', content='new text')
        before = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        app = FastAPI()
        app.include_router(routes.router)
        app.dependency_overrides[routes.get_verified_user] = lambda: self.user
        self.emit.reset_mock()
        with (
            patch.object(Chats, 'get_chat_by_id', AsyncMock(return_value=stale)),
            patch.object(routes, 'publish_event', AsyncMock()) as published,
            patch.object(routes, 'chat_response', AsyncMock(return_value=None)),
        ):
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                # Deleting the parent would also remove the edited pending child.
                for target in ('a', 'r'):
                    response = await client.delete(f'/{self.chat}/messages/{target}')
                    self.assertEqual(response.status_code, 409, response.text)
                    self.assertIn('queue', response.json()['detail'].lower())
                    self.assertEqual(await ChatMessages.get_messages_map_by_chat_id(self.chat), before)
            published.assert_not_awaited()
            self.emit.assert_not_awaited()

    async def test_legacy_delete_with_enhanced_queue_off(self):
        await self.enqueue('a')
        await self.manage('edit', ['a'], message_id='a', expected_content='a', content='new text')
        await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'a', preserve_queue=False)
        self.assertNotIn('a', await ChatMessages.get_messages_map_by_chat_id(self.chat))

    async def test_delete_preserves_running_reply(self):
        await self.enqueue('first')
        await self.enqueue('second')
        await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'first')
        async with Chats._chat_transaction(self.chat) as (_, chat):
            self.assertEqual(chat.current_message_id, 'r')
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['r']['childrenIds'], ['second'])

    async def test_agent_steering_keeps_queued_work_and_pause_on_active_reply(self):
        await self.enqueue('one')
        await self.manage('pause', ['one'])
        steering = {'id': 'steer', 'role': 'user', 'parentId': 'r', 'content': 'report',
                    'meta': {'internal': True, 'status': 'pending', 'type': 'subagent'}}
        await ChatMessages.upsert_message('steer', self.chat, self.user.id, steering)
        turn = await queue.insert_queued_turn(self.chat, self.user, 'r', [steering], {'run_id': 'run'})
        current = turn['assistant_message']['id']
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['one']['parentId'], current)
        self.assertEqual(rows[current]['childrenIds'], ['one'])
        self.assertNotIn('one', rows['r']['childrenIds'])
        self.assertTrue(rows[current]['meta']['queue_paused'])
        self.assertFalse(rows['r'].get('meta', {}).get('queue_paused'))
        self.handler.assert_not_awaited()

    async def test_cancel_after_tool_commit_retires_second_approval(self):
        from open_webui.utils.fork_queue import finalize_cancelled_reply, held
        output = [{'type': 'function_call', 'call_id': 'a', 'status': 'completed'},
                  {'type': 'function_call_output', 'call_id': 'a', 'output': 'done'},
                  {'type': 'function_call', 'call_id': 'b', 'status': 'requires_approval'}]
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'output': output})
        await self.enqueue('one')
        self.assertTrue(await finalize_cancelled_reply({'chat_id': self.chat, 'message_id': 'r'}, self.user))
        reply = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']
        self.assertEqual(reply['output'][:2], output[:2])
        self.assertTrue(held(reply))
        reply['meta']['queue_error_acknowledged'] = True
        self.assertFalse(held(reply))

    async def test_no_mid_turn_steering(self):
        await self.enqueue('one')
        self.assertEqual(await queue.get_queued_messages(self.chat, self.user.id, 'r'), [])

    async def test_saved_across_sessions_and_notified(self):
        self.assertFalse(await self.enqueue('other', NS(id='other')))
        self.assertTrue(await self.enqueue('hello'))
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['r']['childrenIds'], ['hello'])
        self.assertEqual(rows['hello']['meta']['status'], 'pending')
        self.emit.assert_awaited_once()
        self.assertEqual(self.emit.await_args.kwargs['room'], 'user:owner')
        self.assertEqual(self.emit.await_args.args[1]['data']['type'], 'chat:reload')
