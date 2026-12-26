"""Run in a fresh process with PYTHONPATH=backend; never open a user's database."""
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

from open_webui.internal.db import get_async_db
from open_webui.models.chats import Chat
from open_webui.models.chat_messages import ChatMessages
from open_webui.routers import chats


class ActivityTest(unittest.IsolatedAsyncioTestCase):
    async def test_batch_is_private_branch_scoped_and_skips_internal_work(self):
        ids = [str(uuid4()) for _ in range(6)]
        running, failed, stopped, complete, other, absent = ids
        async with get_async_db() as db:
            for chat_id in ids[:-1]:
                db.add(Chat(id=chat_id, user_id='other' if chat_id == other else 'me', chat={},
                            title='test', current_message_id='reply', created_at=1, updated_at=1))
            await db.commit()
            for chat_id, extra in zip(ids, [
                {'done': False, 'meta': {'response_started_at': 123.5}},
                {'done': True, 'error': {'content': 'private'}},
                {'done': True, 'meta': {'response_interrupted': True}},
                            {'done': True, 'usage': {'incomplete': True}}, {'done': True},
            ]):
                await ChatMessages.upsert_message('reply', chat_id, 'me', {
                    'role': 'assistant', 'timestamp': 12, 'content': 'private', **extra,
                })
            for key, parent, meta in [
                ('a', 'reply', {'status': 'pending'}), ('b', 'reply', {'status': 'pending'}),
                ('c', 'old', {'status': 'pending'}), ('d', 'reply', {'status': 'pending', 'internal': True}),
                ('e', 'reply', {}),
            ]:
                await ChatMessages.upsert_message(key, running, 'me', {'role': 'user', 'parentId': parent, 'meta': meta})
            await ChatMessages.upsert_message('f', running, 'me', {
                'role': 'assistant', 'parentId': 'reply', 'meta': {'status': 'pending'},
            })
            with patch.object(db, 'execute', wraps=db.execute) as execute:
                result = await chats.sidebar_activity(chats.SidebarActivityForm(ids=ids), NS(id='me'), db)
                execute.assert_awaited_once()
            self.assertEqual(set(result), {running, failed, stopped, complete})
            self.assertEqual(result[running], {'message_id': 'reply', 'queued': 2, 'started': 123.5, 'status': 'unfinished'})
            self.assertEqual(result[failed]['status'], 'failed')
            self.assertEqual(result[stopped]['status'], 'interrupted')
            self.assertEqual(result[complete]['status'], 'completed')
            self.assertNotIn('private', str(result))

            # Check the actual SQL: a (chat_id, role) search visits the whole user history.
            statement = execute.await_args.args[0].compile(
                dialect=db.bind.dialect, compile_kwargs={'literal_binds': True}
            )
            plan = await (await db.connection()).exec_driver_sql(f'EXPLAIN QUERY PLAN {statement}')
            self.assertTrue(any('parent_id=?' in row[-1] for row in plan))

    async def test_disabled_skips_query(self):
        user = NS(id='me', settings=NS(ui={'fork': {'sidebarActivity': False}}))
        self.assertEqual(await chats.sidebar_activity(chats.SidebarActivityForm(ids=['x']), user, None), {})
