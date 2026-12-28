"""Queue privacy boundaries, against real chat/message/view rows in a temporary DB."""
import unittest
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import test_queue as base
from open_webui.models.chats import Chats
from open_webui.models.shared_chats import SharedChat, SharedChats, ShareChatForm
from open_webui.routers import chats


class QueuePrivacyTest(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.QueueTest.asyncSetUp
    manage = base.QueueTest.manage

    async def queue(self, mid='waiting'):
        msg = {'id': mid, 'content': 'private text', 'files': [{'id': 'private-id', 'name': 'private.txt'}]}
        submission = {'model_id': 'test', 'chat_context': {'messages': [{'role': 'system', 'content': 'private sys'}]}}
        self.assertTrue(await base.queue.queue_user_message(
            self.request, self.chat, self.user, msg, 'r', submission=submission
        ))

    async def test_import_is_inert_and_does_not_mutate_export(self):
        await self.queue()
        exported = (await Chats.get_chat_by_id(self.chat)).chat
        exported['history']['currentId'] = 'waiting'
        rows = exported['history']['messages']
        rows['r']['meta'].update(queue_paused=True, run_id='old', keep='metadata')
        rows['timer'] = {'id': 'timer', 'role': 'user', 'content': 'private timer',
                         'meta': {'internal': True, 'type': 'timer'}}
        flat = {'messages': [rows['r'], dict(rows['waiting'], meta={'status': 'pending'})]}
        form = chats.ChatsImportForm(chats=[{'chat': c, 'current_message_id': 'waiting'} for c in (exported, flat)])
        before = form.model_dump()
        with (patch.object(chats, 'require_chat_import_permission', AsyncMock()),
              patch.object(Chats, 'require_chat_creation_permission', AsyncMock()),
              patch.object(chats, 'publish_event', AsyncMock())):
            imports = await chats.import_chats(self.request, form, self.user, db=None)
        for item in imports:
            with self.subTest(chat=item.id):
                saved = await Chats.get_chat_by_id(item.id)
                self.assertNotIn('private', str(item.chat))
                self.assertEqual(saved.current_message_id, 'r')
                messages = saved.chat['history']['messages']
                self.assertEqual(set(messages), {'r'})
                self.assertTrue(messages['r']['done'])
                self.assertEqual(messages['r']['meta'], {'keep': 'metadata', 'response_interrupted': True})
                with patch.object(base.queue, 'has_active_runs', AsyncMock(return_value=False)):
                    await base.queue.process_pending_internal_messages(self.request, item.id, self.user.id, {'model_id': 'test'})
                self.handler.assert_not_awaited()
        self.assertEqual(form.model_dump(), before)
        self.assertIn('private text', str((await Chats.get_chat_by_id(self.chat)).chat))

    async def settings_keys(self):
        from sqlalchemy import select
        from open_webui.models.chat_views import ChatViewState

        async with base.get_async_db() as db:
            keys = await db.scalars(select(ChatViewState.user_id).where(ChatViewState.chat_id == self.chat))
            return {key for key in keys if not key.startswith('retired-queue:')}

    async def seed_settings(self):
        from open_webui.utils.fork_queue import resume_settings
        from open_webui.models.chat_views import ChatViewState

        await self.queue('one')
        await self.queue('two')
        async with Chats._chat_transaction(self.chat) as (db, chat):
            for mid in ('r', 'unrelated'):
                await resume_settings(db, chat, mid, save={'model_id': 'test'})
            db.add(ChatViewState(user_id='draft:owner', chat_id=self.chat, state={}, updated_at=1))
        self.keep = {'draft:owner', 'queue:owner:unrelated'}
        self.assertEqual(await self.settings_keys(), self.keep | {'queue:owner:r', 'queue:owner:item:one', 'queue:owner:item:two'})

    async def test_delete_item_keeps_sibling_and_fallback_until_last(self):
        await self.seed_settings()
        self.assertIsNotNone(await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'one'))
        self.assertEqual(await self.settings_keys(), self.keep | {'queue:owner:r', 'queue:owner:item:two'})
        from fastapi import HTTPException
        with self.assertRaises(HTTPException) as error:
            await self.queue('one')
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNotNone(await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'two'))
        self.assertEqual(await self.settings_keys(), self.keep)

    async def test_delete_reply_cleans_children_only_on_success(self):
        await self.seed_settings()
        await self.manage('edit', ['one', 'two'], message_id='one', expected_content='private text', content='edited')
        before = await self.settings_keys()
        with self.assertRaisesRegex(Exception, '409'):
            await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'r')
        self.assertEqual(await self.settings_keys(), before)
        self.assertIsNotNone(await Chats.delete_message_from_chat_by_id_and_message_id(self.chat, 'r', preserve_queue=False))
        self.assertEqual(await self.settings_keys(), self.keep)

    def check_shared(self, chat):
        self.assertNotIn('private', str(chat))
        self.assertNotIn('waiting', str(chat))
        history = chat['history']
        self.assertEqual(history['currentId'], 'r')
        self.assertEqual(history['messages']['r']['childrenIds'], [])
        self.assertEqual(history['messages']['r']['content'], 'answer')
        self.assertFalse(history['messages']['r']['done'])

    async def test_snapshot_create_refresh_and_freeze(self):
        await self.queue()
        share = await SharedChats.create(self.chat, self.user.id)
        for action in ('create', 'update', 'freeze'):
            with self.subTest(action=action):
                if action == 'update':
                    await SharedChats.update(share.id, ShareChatForm(share_mode='continue'))
                if action == 'freeze':
                    await SharedChats.set_share_mode(share.id, None)
                async with base.get_async_db() as db:
                    self.check_shared((await db.get(SharedChat, share.id)).chat)
        self.assertIn('private text', str((await Chats.get_chat_by_id(self.chat)).chat))

    async def test_live_and_legacy_snapshot_filter_before_meta_redaction(self):
        await self.queue()
        source = await Chats.get_chat_by_id(self.chat)
        source.current_message_id = source.chat['history']['currentId'] = 'waiting'
        rows = source.chat['history']['messages']
        source.chat['messages'] = deepcopy(list(rows.values()))
        source.chat['messages'][-1].pop('meta', None)
        source.chat['files'] = [*rows['waiting']['files'], {'id': 'keep'}]
        original = deepcopy(source.chat)
        for viewer in (None, NS(id='reader')):
            with self.subTest(viewer=viewer), patch.object(chats, 'get_accessible_folder_files', AsyncMock(side_effect=lambda files, *a, **k: files)):
                data = await chats.shared_chat_response(source, viewer)
                self.check_shared(data['chat'])
                self.assertEqual(data['chat']['files'], [{'id': 'keep'}])
                self.assertEqual(data['current_message_id'], 'r')
        self.assertEqual(source.chat, original)
        self.assertIn('private text', str((await chats.shared_chat_response(source, self.user))['chat']))
