"""Owner-only operations on pending user turns. Never mutate internal agent messages."""

import base64
import time
from contextlib import asynccontextmanager
from typing import Literal
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi import HTTPException
from pydantic import BaseModel

from open_webui.env import WEBUI_SECRET_KEY
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.chat_views import ChatViewState
from open_webui.models.chats import Chats
from open_webui.utils.fork_settings import fork_enabled
from open_webui.utils.json_codec import JSONCodec
from open_webui.utils.session_records import has_pending_tool_approval


class QueueChange(BaseModel):
    action: Literal['pause', 'resume', 'clear', 'remove', 'reorder', 'edit']
    parent_id: str
    ids: list[str]
    revisions: dict[str, str] | None = None
    require_paused: bool = False
    expected_done: bool | None = None
    order: list[str] | None = None
    message_id: str | None = None
    content: str | None = None
    expected_content: str | None = None


def _resume_settings(run):
    # Keep only original instructions and selections. Never persist the assembled
    # prompt, transcript, session, variables, files or arbitrary provider options.
    context = run.get('chat_context') or {}
    params = context.get('params') or {}
    allowed = {
        'temperature', 'top_p', 'min_p', 'top_k', 'seed', 'max_tokens', 'num_ctx', 'num_predict',
        'presence_penalty', 'frequency_penalty', 'repeat_penalty', 'repeat_last_n', 'reasoning_effort',
        'think', 'function_calling', 'tool_approval_mode', 'compact_token_threshold', 'stream_delta_chunk_size',
        'mirostat', 'mirostat_eta', 'mirostat_tau', 'num_batch', 'num_keep', 'num_gpu', 'num_thread',
        'use_mmap', 'use_mlock', 'keep_alive', 'stream_response',
    }
    options = {k: v for k, v in params.items() if k in allowed and isinstance(v, (str, int, float))}
    for key in ('stop', 'reasoning_tags'):
        value = params.get(key)
        if isinstance(value, (str, bool)) or (isinstance(value, list) and all(isinstance(s, str) for s in value)):
            options[key] = value
    flags = run.get('features') or {}
    features = {}
    for key in ('voice', 'web_search', 'memory', 'code_interpreter', 'image_generation', 'video_generation'):
        value = flags.get(key) if isinstance(flags, dict) else None
        if isinstance(value, bool):
            features[key] = value
        elif key in ('image_generation', 'video_generation') and isinstance(value, dict):
            if isinstance(value.get('model'), str):
                features[key] = {'model': value['model']}
    settings = {'features': features}
    for key in ('tool_ids', 'skill_ids', 'filter_ids'):
        if isinstance(run.get(key), list):
            settings[key] = [item for item in run[key] if isinstance(item, str)]
    original = {}
    if 'params' in context:
        original['params'] = options
    if 'messages' in context:
        original['messages'] = [
            {'role': 'system', 'content': m['content']}
            for m in context['messages'] or []
            if isinstance(m, dict) and m.get('role') == 'system' and isinstance(m.get('content'), str)
        ]
    if original:
        settings['chat_context'] = original
    return settings


def _cipher(chat, parent):
    scope = JSONCodec.dumps(['queue-v1', chat.user_id, chat.id, parent]).encode()
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=scope).derive(WEBUI_SECRET_KEY.encode())
    return Fernet(base64.urlsafe_b64encode(key))


async def resume_settings(db, chat, parent, *, save=None):
    # Private namespace like drafts, removed with the chat. Only touch this
    # under the chat lock; duplicate idle callbacks must not replace a snapshot.
    owner = f'queue:{chat.user_id}:{parent}'
    row = await db.get(ChatViewState, (owner, chat.id))
    if save is not None:
        if not row and WEBUI_SECRET_KEY:
            data = JSONCodec.dumps(_resume_settings(save)).encode()
            state = _cipher(chat, parent).encrypt(data).decode()
            db.add(ChatViewState(user_id=owner, chat_id=chat.id, state=state, updated_at=int(time.time())))
        return
    if row:
        await db.delete(row)
        if WEBUI_SECRET_KEY and isinstance(row.state, str):
            try:
                return JSONCodec.loads(_cipher(chat, parent).decrypt(row.state.encode()))
            except InvalidToken:
                pass  # Rotated server key: fall back to saved chat settings.
    return {}


def position(message: dict) -> int:
    value = (message.get('meta') or {}).get('queue_position')
    return value if isinstance(value, int) else 0


def pending_user_turn(message: dict) -> bool:
    meta = message.get('meta') or {}
    return (
        message.get('role') == 'user' and not message.get('childrenIds')
        and meta.get('status') == 'pending' and meta.get('internal') is not True
    )


def unsuccessful_chunk(data: dict) -> bool:
    """A later stop (including a Pipe's synthetic stop) cannot undo an earlier failure."""
    if not isinstance(data, dict) or data.get('error'):
        return True
    event = data.get('type')
    if event in ('response.failed', 'response.cancelled', 'response.canceled', 'response.incomplete', 'error'):
        return True
    if event == 'response.completed':
        response = data.get('response') or {}
        return not isinstance(response, dict) or bool(response.get('error') or response.get('status') != 'completed')
    choices = data.get('choices') or []
    if not choices:
        return False
    choice = choices[0]
    return bool(choice.get('error') or choice.get('finish_reason') not in (
        None, '', 'stop', 'completed', 'tool_calls', 'function_call'
    ))


def incomplete_non_stream(response: dict) -> bool:
    """A saved turn needs a terminal choice and a result, even when there is no SSE."""
    choices = response.get('choices')
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return True
    choice = choices[0]
    message = choice.get('message')
    return (
        unsuccessful_chunk(response) or choice.get('finish_reason') not in ('stop', 'completed')
        or not isinstance(message, dict) or not (message.get('content') or response.get('output'))
    )


async def recover_local_queues(redis):
    """At single-server startup there are no surviving local runs. Never replay one.

    Shared databases and distributed workers cannot infer run ownership at boot.
    Limit recovery to the fork's own pending turns on the selected branch.
    """
    from sqlalchemy import select
    from open_webui.env import REDIS_URL, UVICORN_WORKERS, WEBSOCKET_MANAGER, WEBSOCKET_REDIS_URL
    from open_webui.internal.db import get_async_db
    from open_webui.models.chat_messages import ChatMessage
    from open_webui.models.chats import Chat
    from open_webui.models.users import Users

    if redis is not None or REDIS_URL or WEBSOCKET_REDIS_URL or WEBSOCKET_MANAGER == 'redis' or UVICORN_WORKERS != 1:
        return
    async with get_async_db() as db:
        if db.bind.dialect.name != 'sqlite':
            return
        rows = (await db.execute(
            select(Chat.id, Chat.current_message_id, Chat.user_id).join(
                ChatMessage, Chat.id == ChatMessage.chat_id
            ).where(
                ChatMessage.role == 'user', ChatMessage.user_id == Chat.user_id,
                ChatMessage.parent_id == Chat.current_message_id,
                ChatMessage.meta['status'].as_string() == 'pending',
                ChatMessage.meta['queue_position'].as_integer() > 0,
            ).distinct()
        )).all()
    for chat_id, parent, owner in rows:
        user = await Users.get_user_by_id(owner)
        if not user or not fork_enabled(user, 'enhancedQueue'):
            continue
        async with Chats.edit_message_output(chat_id, parent) as reply:
            if not reply or reply.get('role') != 'assistant' or has_pending_tool_approval(reply.get('output')):
                continue
            meta = dict(reply.get('meta') or {})
            if reply.get('done') is False:
                reply['done'] = True
                reply['error'] = {'content': 'Server restarted. Check the previous action before resuming the queue.'}
                meta['response_ended_at'] = time.time()
                if fork_enabled(user, 'sidebarActivity'):
                    meta['response_interrupted'] = True
            # Covers a crash between saving a completed reply and claiming the next turn.
            reply['meta'] = {**meta, 'queue_paused': True}


def held(reply: dict) -> bool:
    meta = reply.get('meta') or {}
    return bool(meta.get('queue_paused') or has_pending_tool_approval(reply.get('output'))
                or ((reply.get('error') or meta.get('queue_incomplete')) and not meta.get('queue_error_acknowledged')))


@asynccontextmanager
async def notify_after_pause(chat_id, user_id):
    """Emit only after the enclosing database operation has committed, even on early return."""
    from open_webui.utils.subagents import notify_queue_change

    paused = []
    yield paused
    if paused:
        await notify_queue_change(chat_id, user_id, paused[0])


async def mark_launch_failed(chat_id, message_id, user_id):
    from open_webui.utils.subagents import notify_queue_change

    async with Chats.edit_message_output(chat_id, message_id) as reply:
        if not reply or reply.get('done'):
            return
        reply['done'] = True
        reply['error'] = {'content': 'Could not start the queued reply. Retry this turn.'}
        reply['meta'] = {**(reply.get('meta') or {}), 'queue_paused': True}
    await notify_queue_change(chat_id, user_id, message_id)


async def change_queue(request, chat_id, change: QueueChange, user):
    from open_webui.utils.subagents import notify_queue_change, process_pending_internal_messages

    if not fork_enabled(user, 'enhancedQueue'):
        raise HTTPException(403, 'Sequential queue disabled.')
    parent = change.parent_id
    action = change.action
    async with Chats._chat_transaction(chat_id) as (db, chat):
        if not chat or chat.user_id != user.id:
            raise HTTPException(404, 'Chat not found.')
        messages = await ChatMessages.get_messages_map_by_chat_id(chat_id, db=db) or {}
        reply = messages.get(parent) or {}
        items = [m for m in messages.values() if m.get('parentId') == parent and pending_user_turn(m)]
        ids = [m['id'] for m in sorted(items, key=position)]
        if reply.get('role') != 'assistant' or chat.current_message_id != parent or ids != change.ids:
            raise HTTPException(409, 'Queue changed. Refresh before retrying.')
        if action in ('clear', 'remove', 'resume'):
            revisions = {m['id']: m['meta']['queue_revision'] for m in items if m['meta'].get('queue_revision')}
            if revisions != (change.revisions or {}):
                raise HTTPException(409, 'Queue changed. Refresh before retrying.')

        meta = dict(reply.get('meta') or {})
        # A delayed Resume must not acknowledge a failure or stop that occurred
        # after the click. Old tabs must refresh before resuming.
        if action == 'resume' and (not meta.get('queue_paused') or change.expected_done != bool(reply.get('done'))):
            raise HTTPException(409, 'Turn changed. Review it before resuming.')
        dirty = []
        if action == 'reorder':
            if not change.order or sorted(change.order) != sorted(ids):
                raise HTTPException(422, 'Expected an exact permutation of pending messages.')
            for index, mid in enumerate(change.order, 1):
                messages[mid]['meta']['queue_position'] = index
                dirty.append(mid)
        elif action == 'edit':
            if change.require_paused and not meta.get('queue_paused'):
                raise HTTPException(409, 'Queue resumed. Pause before saving edits.')
            if change.message_id not in ids or change.expected_content is None or change.content is None:
                raise HTTPException(422, 'Expected a pending message, original text and replacement text.')
            item = messages[change.message_id]
            if item.get('content', '') != change.expected_content:
                raise HTTPException(409, 'Message changed. Refresh before retrying.')
            if not change.content.strip() and not item.get('files'):
                raise HTTPException(422, 'Expected text or attachments.')
            item['content'] = change.content
            item['meta']['queue_revision'] = str(uuid4())
            dirty.append(change.message_id)
        elif action in ('clear', 'remove'):
            removed = set(ids)
            if action == 'remove':
                if not change.message_id or change.message_id not in ids:
                    raise HTTPException(422, 'Expected a pending message.')
                removed = {change.message_id}
            if len(removed) == len(ids):
                await resume_settings(db, chat, parent)
            await ChatMessages.delete_message_ids_by_chat_id(chat_id, removed, db=db)
            reply['childrenIds'] = [mid for mid in reply.get('childrenIds', []) if mid not in removed]
            dirty.append(parent)
        else:
            meta['queue_paused'] = action == 'pause' or has_pending_tool_approval(reply.get('output'))
            if not meta['queue_paused'] and not ids:
                await resume_settings(db, chat, parent)
            if action == 'resume' and (reply.get('error') or meta.get('queue_incomplete')):
                meta['queue_error_acknowledged'] = True
            reply['meta'] = meta
            dirty.append(parent)
        for mid in dirty:
            await ChatMessages.upsert_message(mid, chat_id, user.id, messages[mid], db=db)
        saved = chat.chat or {}
        paused = bool(meta.get('queue_paused'))

    await notify_queue_change(chat_id, user.id, parent)
    # A running turn will drain on completion. For an idle chat use its saved
    # context, never a stale browser's transcript or a stored bearer token.
    if action == 'resume' and ids and not paused and reply.get('done'):
        run = {
            'model_id': reply.get('model'),
            'machine_id': saved.get('machine_id'),
            'tool_ids': saved.get('toolIds') or [],
            'skill_ids': saved.get('skillIds') or [],
            'chat_context': {
                'params': saved.get('params') or {},
                'messages': [{'role': 'system', 'content': saved['system']}] if saved.get('system') else [],
            },
        }
        await process_pending_internal_messages(request, chat_id, user.id, run, reply_id=parent)
    return {'paused': paused}
