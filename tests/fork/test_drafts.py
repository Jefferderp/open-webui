"""Run alone, with PYTHONPATH=backend; never use a live database."""
import asyncio
import os
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

from open_webui.internal.db import get_async_db
from open_webui.models.chat_views import ChatViewStates
from open_webui.models.chats import Chat, Chats
from open_webui.models.files import File
from open_webui.models.users import User, Users
from open_webui.routers.chats import get_verified_user, router
from open_webui.socket.main import sio


class DraftTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.owner = str(uuid4())
        self.chat = str(uuid4())
        self.user = NS(id=self.owner, role='user', settings=NS(ui={}))
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_verified_user] = lambda: self.user
        self.client = await self.enterAsyncContext(AsyncClient(transport=ASGITransport(app=app), base_url='http://test'))
        async with get_async_db() as db:
            db.add(User(id=self.owner, name='Test', email=f'{self.owner}@test.org', role='user',
                        last_active_at=1, updated_at=1, created_at=1))
            db.add(Chat(id=self.chat, user_id=self.owner, chat={}, title='test', created_at=1, updated_at=1))
            await db.commit()

    def url(self, key):
        return f'/drafts/{key}?user_id={self.user.id}'

    def save(self, key, version, prompt, files=None):
        return self.client.put(self.url(key), json={'version': version, 'prompt': prompt, 'files': files or []})

    async def test_initial_insert_after_deletion(self):
        emit = self.enterContext(patch.object(sio, 'emit'))
        for key in [self.chat, 'new']:
            async def body():
                # Dependencies have checked ownership, but the PUT hasn't read its body yet.
                if key == 'new':
                    self.assertTrue(await Users.delete_user_by_id(self.owner))
                else:
                    self.assertTrue(await Chats.delete_chat_by_id(self.chat))
                yield b'{"version":0,"prompt":"late","files":[]}'

            with self.subTest(key=key):
                response = await self.client.put(self.url(key), content=body())
                self.assertEqual(response.status_code, 404)
                async with get_async_db() as db:
                    chat_id = '' if key == 'new' else key
                    self.assertIsNone(await ChatViewStates.get(f'draft:{self.owner}', chat_id, db))
        self.assertNotIn('draft:changed', [call.args[0] for call in emit.await_args_list])

    async def test_disable_while_put_body_is_in_flight(self):
        # The signed-in user dependency is a snapshot taken before reading the body.
        self.assertEqual((await self.save(self.chat, 0, 'existing')).status_code, 200)
        emit = self.enterContext(patch.object(sio, 'emit'))
        for key, version in [('new', 0), (self.chat, 1)]:
            await Users.update_user_settings_by_id(self.owner, {'ui': {'fork': {'serverDrafts': True}}})

            async def body():
                await Users.update_user_settings_by_id(self.owner, {'ui': {'fork': {'serverDrafts': False}}})
                yield b'{"version":%d,"prompt":"late","files":[]}' % version

            with self.subTest(key=key):
                response = await self.client.put(self.url(key), content=body())
                self.assertEqual(response.status_code, 403)
                async with get_async_db() as db:
                    state = await ChatViewStates.get(f'draft:{self.owner}', '' if key == 'new' else key, db)
                    self.assertEqual(state and state['prompt'], 'existing' if version else None)
        self.assertNotIn('draft:changed', [call.args[0] for call in emit.await_args_list])

    async def test_file_only_restore_and_deletion(self):
        fid = str(uuid4())
        async with get_async_db() as db:
            db.add(File(id=fid, user_id=self.owner, filename='a.png', path='/private',
                        meta={'size': 42, 'content_type': 'image/png', 'secret': 'hidden'}, data={'content': 'hidden'}))
            await db.commit()
        for key in [self.chat, 'new']:
            self.assertEqual((await self.save(key, 0, '', [{'id': fid, 'context': 'full'}])).status_code, 200)
            read = await self.client.get(self.url(key))
            attachment, = read.json()['files']
            self.assertEqual((attachment['url'], attachment['name'], attachment['context']), (fid, 'a.png', 'full'))
            self.assertNotIn('hidden', read.text)
            self.assertNotIn('/private', read.text)
        async with get_async_db() as db:
            self.assertIsNone(await ChatViewStates.get(self.owner, self.chat, db))
            self.assertEqual((await db.get(Chat, self.chat)).chat, {})
            await db.delete(await db.get(File, fid))
            await db.commit()
        self.assertEqual((await self.client.get(self.url('new'))).json()['files'], [])
        self.assertTrue(await Chats.delete_chat_by_id(self.chat))
        async with get_async_db() as db:
            self.assertIsNone(await ChatViewStates.get(f'draft:{self.owner}', self.chat, db))

    async def test_privacy_and_disabled(self):
        stale_url = self.url('new')
        await self.save('new', 0, 'secret')
        other = str(uuid4())
        fid = str(uuid4())
        async with get_async_db() as db:
            db.add(User(id=other, name='Other', email=f'{other}@test.org', role='admin',
                        last_active_at=1, updated_at=1, created_at=1))
            db.add(File(id=fid, user_id=self.owner, filename='private'))
            await db.commit()
        self.user.id = other
        self.user.role = 'admin'
        self.assertEqual((await self.client.get(stale_url)).status_code, 403)
        self.assertEqual((await self.client.get(self.url('new'))).json()['prompt'], '')
        for key in [self.chat, 'temporary:abc', 'local:abc', 'channel:x', 'folder:x']:
            self.assertEqual((await self.client.get(self.url(key))).status_code, 404)
            self.assertEqual((await self.save(key, 0, 'x')).status_code, 404)
        self.assertEqual((await self.save('new', 0, '', [{'id': fid}])).status_code, 422)
        self.assertEqual((await self.save('new', 0, '', [{'id': fid, 'url': 'data:secret'}])).status_code, 422)
        self.assertEqual((await self.save('new', 0, 'x' * 100001)).status_code, 422)
        self.assertEqual((await self.save('new', 0, 'x' * 1048576)).status_code, 413)
        self.user.settings.ui = {'fork': {'serverDrafts': False}}
        self.assertEqual((await self.client.get(self.url('new'))).status_code, 403)
        self.assertEqual((await self.save('new', 0, 'x')).status_code, 403)

    async def test_temporary_only_accounts(self):
        permissions = {'chat': {'temporary': True, 'temporary_enforced': True}}
        with patch('open_webui.utils.access_control.get_permissions', return_value=permissions):
            for key in ['new', self.chat]:
                self.assertEqual((await self.client.get(self.url(key))).status_code, 403)
                self.assertEqual((await self.save(key, 0, 'private')).status_code, 403)

    async def test_private_roundtrip_and_stale_tabs(self):
        emit = self.enterContext(patch.object(sio, 'emit'))
        for key in [self.chat, 'new']:
            self.assertEqual((await self.client.get(self.url(key))).json(), {'version': 0, 'prompt': '', 'files': []})
            for version in [0, 1]:
                writes = await asyncio.gather(*(self.save(key, version, text) for text in ['left', 'right']))
                self.assertEqual(sorted(r.status_code for r in writes), [200, 409])
                read = await self.client.get(self.url(key))
                self.assertIn('no-store', read.headers['cache-control'])
                self.assertEqual(read.json()['prompt'], 'left' if writes[0].is_success else 'right')
                self.assertEqual((await self.save(key, version, '')).status_code, 409)
            self.assertEqual((await self.save(key, 2, '')).status_code, 200)
            emit.assert_awaited_with('draft:changed', {'key': key, 'version': 3}, room=f'user:{self.owner}')
            self.assertEqual((await self.save(key, 2, 'resurrect')).status_code, 409)
            self.assertEqual((await self.client.get(self.url(key))).json(), {'version': 3, 'prompt': '', 'files': []})
