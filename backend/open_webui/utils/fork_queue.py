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
    action: Literal['pause', 'resume', 'clear', 'remove', 'reorder', 'edit', 'select']
    previous_id: str | None = None
    parent_id: str
    ids: list[str]
    expected_revision: int | None = None
    require_paused: bool = False
    expected_done: bool | None = None
    order: list[str] | None = None
    message_id: str | None = None
    content: str | None = None
    expected_content: str | None = None


def _queue_revision(value) -> int:
    # Imported assistant counters must be safe integers in the browser too.
    if type(value) is float and value.is_integer():
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**53 else 0


def advance_queue(reply, **changes):
    # All writers hold the chat lock. A pause after a resume is a new decision,
    # even when the ordered messages and the generation state are identical.
    meta = reply.get('meta') or {}
    revision = _queue_revision(meta.get('queue_revision'))
    reply['meta'] = {**meta, **changes, 'queue_revision': _queue_revision(revision + 1)}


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
    # Model shortcuts select named options. Do not snapshot unrelated models
    # or expanded provider parameters; dispatch revalidates the option names.
    controls = params.get('model_controls')
    model = run.get('model_id')
    if isinstance(model, str) and isinstance(controls, dict) and model in controls:
        choices = controls[model]
        if not isinstance(choices, dict) or not all(isinstance(v, str) for v in choices.values()):
            raise HTTPException(400, 'Invalid queued model controls.')
        options['model_controls'] = {model: choices}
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
    # Never inherit an unrelated turn's execution target. The ordinary
    # completion path still authorizes the selected machine at dispatch.
    if 'machine_id' in run:
        machine = run['machine_id']
        if machine is not None and not isinstance(machine, str):
            raise HTTPException(400, 'Invalid queued machine.')
        settings['machine_id'] = machine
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


async def resume_settings(db, chat, parent, *, save=None, item=False):
    # Private namespace like drafts, removed with the chat. Only touch this
    # under the chat lock; duplicate idle callbacks must not replace a snapshot.
    if item:
        parent = f'item:{parent}'
    owner = f'queue:{chat.user_id}:{parent}'
    row = await db.get(ChatViewState, (owner, chat.id))
    if save is not None:
        if item and (row or not WEBUI_SECRET_KEY):
            raise HTTPException(409, 'Unable to save queue settings. Refresh and retry.')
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


def clone_transcript(source: dict, user, *, shared: dict | None = None) -> dict:
    # Shared views redact other authors' metadata. Inspect the original for
    # queue ownership, but only ever copy the viewer's permitted transcript.
    view = shared if shared is not None else source
    if not fork_enabled(user, 'enhancedQueue'):
        history = ((source.get('history') or {}).get('messages') or {}).values()
        flat = source.get('messages') or []
        if not any(
            pending_user_turn(row) and ('queue_position' in row['meta'] or row['meta'].get('queue_settings'))
            for rows in (history, flat) for row in rows
        ):
            return view
    return transcript_copy(source, view=view)


def transcript_copy(source: dict, *, view: dict | None = None) -> dict:
    """A cloned transcript has no running task and must not inherit executable work."""
    from copy import deepcopy

    result = deepcopy(view if view is not None else source)
    history = result.get('history') or {}
    messages = history.get('messages') or {}
    original = (source.get('history') or {}).get('messages') or {}
    # Idle processing accepts legacy internal leaves even without a status.
    # Use history to distinguish them from reports that already got a reply.
    def pending(row):
        if row.get('role') != 'user':
            return False
        meta = row.get('meta') or {}
        return meta.get('status') == 'pending' or (
            meta.get('internal') is True and not row.get('childrenIds')
            and (meta.get('type') == 'timer' or (
                meta.get('type') in ('subagent', 'process', 'message') and meta.get('status') is None
            ))
        )

    removed = {mid for mid, row in original.items() if pending(row)}
    tip = history.get('currentId')
    seen = set()
    while tip in removed and tip in messages and tip not in seen:
        seen.add(tip)
        tip = messages[tip].get('parentId')
    if seen:
        history['currentId'] = tip if tip in messages and tip not in removed else None
    if isinstance(result.get('messages'), list):
        flat = result['messages']
        originals = source['messages']
        removed.update(m['id'] for m in originals if m.get('id') and m['id'] not in original and pending(m))
        result['messages'] = [
            row for row, raw in zip(flat, originals, strict=True)
            if row.get('id') not in removed and (row.get('id') in original or not pending(raw))
        ]
    for mid in removed:
        messages.pop(mid, None)
    for row in [*messages.values(), *(result.get('messages') or [])]:
        if removed and row.get('childrenIds'):
            row['childrenIds'] = [mid for mid in row['childrenIds'] if mid not in removed]
        if row.get('role') == 'assistant':
            meta = row.get('meta') or {}
            for key in ('queue_paused', 'queue_revision', 'queue_error_acknowledged', 'run_id'):
                meta.pop(key, None)
            # A copied tool request has no owning run. Keep the transcript but
            # never offer the original approval or replay an unfinished job.
            approvals = _unresolved_calls(row.get('output'))
            if row.get('done') is False or approvals:
                for item in approvals:
                    item['status'] = 'incomplete'
                    item.pop('approved', None)
                    item.pop('agent_resolution', None)
                row['done'] = True
                row['meta'] = {**meta, 'response_interrupted': True}
    return result


async def pause_before_cancel(chat_id, *, active_only=False):
    # Stop and delete can wake completion callbacks. Hold pending work under
    # the same lock as dispatch; Stop only affects the current branch.
    async with Chats._chat_transaction(chat_id) as (db, chat):
        if not chat:
            return
        if active_only and not await ChatMessages.has_queued_message(chat_id, chat.current_message_id, db=db):
            return
        rows = await ChatMessages.get_messages_map_by_chat_id(chat_id, db=db) or {}
        for mid in {m.get('parentId') for m in rows.values() if pending_user_turn(m)}:
            if active_only and mid != chat.current_message_id:
                continue
            if parent := rows.get(mid):
                advance_queue(parent, queue_paused=True)
                await ChatMessages.upsert_message(mid, chat_id, chat.user_id, parent, db=db)
                if active_only:
                    return mid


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
            reply['meta'] = meta
            advance_queue(reply, queue_paused=True)


def cancelled_meta(user) -> dict:
    # Cancellation confirms only that WebUI stopped listening, not remote tool termination.
    meta = {}
    if fork_enabled(user, 'enhancedQueue'):
        meta['queue_cancelled'] = True
    if fork_enabled(user, 'sidebarActivity'):
        meta['response_interrupted'] = True
    return meta


def _unresolved_calls(output):
    from open_webui.utils.tool_approval import pending_tool_calls

    if not isinstance(output, list):
        return []
    return pending_tool_calls([item for item in output if isinstance(item, dict)])


def _retire_calls(calls):
    for call in calls:
        call['status'] = 'incomplete' if call.get('status') == 'in_progress' else 'rejected'
        call.pop('approved', None)
        call.pop('agent_resolution', None)


async def cancel_pending_approval(chat, message_id, snapshot, user) -> list | None:
    """Stop only the approval observed before locking; return committed output for events."""
    from copy import deepcopy
    from open_webui.models.chat_messages import ChatMessage

    # An unanswered approval enables Stop, but a sibling may already be
    # approved and queued. Fence and retire the entire unresolved set.
    expected = _unresolved_calls(snapshot.get('output'))
    if not any(has_pending_tool_approval([call]) and not call.get('agent_resolution') for call in expected):
        return None
    async with Chats._chat_transaction(chat.id) as (db, locked_chat):
        if not locked_chat or locked_chat.user_id != chat.user_id:
            return None
        reply = await db.get(ChatMessage, f'{chat.id}-{message_id}')
        if (
            not reply or reply.chat_id != chat.id or reply.role != 'assistant' or reply.done is not False
            or (reply.user_id or locked_chat.user_id) != user.id
            or (reply.meta or {}).get('run_id') != (snapshot.get('meta') or {}).get('run_id')
        ):
            return None

        # A tool decision can commit before Continue assigns its new run_id.
        output = deepcopy(reply.output)
        pending = _unresolved_calls(output)
        if pending != expected:
            return None
        _retire_calls(pending)
        reply.output = output
        reply.done = True
        if flags := cancelled_meta(user):
            reply.meta = {**(reply.meta or {}), **flags}
        reply.updated_at = int(time.time())
    return output


async def finalize_cancelled_reply(metadata, user, *, output=None, usage=None) -> bool:
    """Only Stop an unfinished reply still owned by the cancelling run."""
    # A task can outlive its final save (outlet filters, titles, follow-ups).
    # Check under the same lock as Continue, which reopens the row with a new run_id.
    async with Chats.edit_message_output(metadata['chat_id'], metadata['message_id']) as reply:
        if not reply or reply.get('role') != 'assistant' or reply.get('done') is not False:
            return False
        meta = dict(reply.get('meta') or {})
        if meta.get('run_id') != metadata.get('run_id'):
            return False
        meta.setdefault('response_ended_at', time.time())
        reply.update(done=True, meta={**meta, **cancelled_meta(user)})
        if output is not None:
            reply['output'] = output
        # Stop may arrive between a tool's result commit and its socket event.
        # Retire unexecuted decisions in the same transaction as done=True.
        if reply['meta'].get('queue_cancelled'):
            _retire_calls(_unresolved_calls(reply.get('output')))
        if usage:
            reply['usage'] = {**usage, 'incomplete': True}
    return True


def replayable_turns(chain: list[dict]) -> list[dict]:
    """Filter a selected branch for inference only. Never edit the saved transcript.

    Dropping just the empty assistant leaves consecutive user prompts, which
    providers can concatenate. Drop the paired instruction and any partial tool
    output together. Explicit regeneration still ends at the requested user row.
    """
    kept = []
    for row in chain:
        meta = row.get('meta') or {}
        # A partial text answer is context, not a revoked instruction. An
        # activity flag alone is ambiguous (older Stops and in-flight clones).
        text = row.get('content')
        partial_text = (
            meta.get('queue_incomplete') and isinstance(text, str) and text.strip()
            and all(isinstance(item, dict) and item.get('type') == 'message' for item in row.get('output') or [])
        )
        if row.get('role') == 'assistant' and (
            meta.get('queue_cancelled') or row.get('error')
            or ((meta.get('response_interrupted') or meta.get('queue_incomplete')) and not partial_text)
        ):
            if kept and kept[-1].get('role') == 'user' and kept[-1].get('id') == row.get('parentId'):
                kept.pop()
            continue
        kept.append(row)
    return kept


def needs_review(reply: dict) -> bool:
    meta = reply.get('meta') or {}
    return bool(reply.get('error') or meta.get('queue_incomplete') or meta.get('queue_cancelled'))


def held(reply: dict) -> bool:
    meta = reply.get('meta') or {}
    return bool(meta.get('queue_paused') or has_pending_tool_approval(reply.get('output'))
                or (needs_review(reply) and not meta.get('queue_error_acknowledged')))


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
        advance_queue(reply, queue_paused=True)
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
        if action == 'select':
            # Navigation is not permission to run. Only switch between idle replies
            # and reject a stale browser if another client changed the branch.
            current = messages.get(chat.current_message_id) or {}
            if (chat.archived or not change.previous_id or chat.current_message_id not in (change.previous_id, parent)
                    or current.get('done') is not True or reply.get('done') is not True
                    or reply.get('role') != 'assistant' or not (reply.get('meta') or {}).get('queue_paused')):
                raise HTTPException(409, 'Branch changed or still running. Refresh before switching queues.')
            chat.current_message_id = parent
            return {'paused': True}
        meta = dict(reply.get('meta') or {})
        if (reply.get('role') != 'assistant' or chat.current_message_id != parent or ids != change.ids
                or change.expected_revision != _queue_revision(meta.get('queue_revision'))):
            raise HTTPException(409, 'Queue changed. Refresh before retrying.')
        if action == 'resume' and chat.archived:
            raise HTTPException(409, 'Unarchive this chat before resuming.')
        # A delayed Resume must not acknowledge a failure or stop that occurred
        # after the click. Old tabs must refresh before resuming.
        if action == 'resume' and (not meta.get('queue_paused') or change.expected_done != bool(reply.get('done'))):
            raise HTTPException(409, 'Turn changed. Review it before resuming.')
        dirty = [parent]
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
            # Older DELETE clients rely on this marker, not on the parent version.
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
            for mid in removed:
                if messages[mid]['meta'].get('queue_settings'):
                    await resume_settings(db, chat, mid, item=True)
            await ChatMessages.delete_message_ids_by_chat_id(chat_id, removed, db=db)
            reply['childrenIds'] = [mid for mid in reply.get('childrenIds', []) if mid not in removed]
        else:
            meta['queue_paused'] = action == 'pause' or has_pending_tool_approval(reply.get('output'))
            if not meta['queue_paused'] and not ids:
                await resume_settings(db, chat, parent)
            if action == 'resume' and needs_review(reply):
                meta['queue_error_acknowledged'] = True
        reply['meta'] = meta
        advance_queue(reply)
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
