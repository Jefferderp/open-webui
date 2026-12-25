"""A stale ORM object must not silently undo another client's opt-outs."""
import os
import tempfile
import unittest
from uuid import uuid4

_tmp = tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=_tmp.name, DATABASE_URL=f'sqlite:///{_tmp.name}/webui.db',
                  OFFLINE_MODE='true', WEBUI_SECRET_KEY=str(uuid4()), REDIS_URL='')

from open_webui import config  # Initialize the disposable database.
from open_webui.internal.db import get_async_db
from open_webui.models.users import User, Users


class SettingsMergeTest(unittest.IsolatedAsyncioTestCase):
    async def test_stale_preferences_cannot_reset_a_draft_opt_out(self):
        uid = str(uuid4())
        async with get_async_db() as client:
            user = User(id=uid, email=f'{uid}@example.com', name='Test', role='user', variables={},
                        created_at=1, updated_at=1, last_active_at=1, settings={'ui': {'fork': {'chatPin': False}}})
            client.add(user)
            await client.commit()
            await client.refresh(user)  # Keep this session's pre-update identity map.
            await Users.update_user_settings_by_id(uid, {'ui': {'fork': {'serverDrafts': False}}})
            saved = await Users.update_user_settings_by_id(uid, {'ui': {'textScale': 2}}, db=client)
            self.assertEqual(saved.settings.ui['fork'], {'chatPin': False, 'serverDrafts': False})
            self.assertEqual(saved.settings.ui['textScale'], 2)
