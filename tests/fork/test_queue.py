"""Run in a fresh process against the wheel (or PYTHONPATH=backend)."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from uuid import uuid4

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

from open_webui.internal.db import get_async_db
from open_webui.models.chats import Chat, Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.utils import subagents as queue
from open_webui.socket.main import sio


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

        if action == 'resume' and 'expected_done' not in kwargs:
            reply = (await ChatMessages.get_messages_map_by_chat_id(self.chat))['r']
            kwargs['expected_done'] = bool(reply.get('done'))
        change = QueueChange(action=action, parent_id='r', ids=ids, **kwargs)
        return await change_queue(self.request, self.chat, change, self.user)

    async def finish(self, **fields):
        await ChatMessages.upsert_message('r', self.chat, self.user.id, {'done': True, **fields})
        await queue.process_pending_internal_messages(
            self.request, self.chat, self.user.id, {'model_id': 'test'}, reply_id='r'
        )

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
        await self.manage('edit', ['a'], message_id='a', expected_content='a', content='edited on phone')
        for action in ('clear', 'resume'):
            with self.assertRaises(HTTPException) as stale:
                await self.manage(action, ['a'], revisions={})
            self.assertEqual(stale.exception.status_code, 409)
        self.handler.assert_not_awaited()
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        self.assertEqual(rows['a']['content'], 'edited on phone')
        await self.manage('resume', ['a'], revisions={'a': rows['a']['meta']['queue_revision']})
        self.handler.assert_awaited_once()

    async def test_remove_one_rejects_remote_edit_and_keeps_siblings(self):
        from fastapi import HTTPException

        await self.enqueue('a')
        await self.enqueue('b')
        await self.manage('edit', ['a', 'b'], message_id='a', expected_content='a', content='changed')
        with self.assertRaises(HTTPException) as stale:
            await self.manage('remove', ['a', 'b'], message_id='a', revisions={})
        self.assertEqual(stale.exception.status_code, 409)
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        await self.manage('remove', ['a', 'b'], message_id='a', revisions={'a': rows['a']['meta']['queue_revision']})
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
        rows = await ChatMessages.get_messages_map_by_chat_id(self.chat)
        revisions = {'b': rows['b']['meta']['queue_revision']}
        self.assertFalse((await self.manage('resume', ['b', 'a'], revisions=revisions))['paused'])
        self.handler.assert_awaited_once()
        sent = self.handler.await_args.args[1]['user_message']
        self.assertEqual(sent['content'], 'edited')
        self.assertEqual(sent['files'][0]['id'], 'b')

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
