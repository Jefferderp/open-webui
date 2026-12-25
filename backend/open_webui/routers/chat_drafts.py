"""Owner-only composer state, separate from chat history, exports and shared views."""

from contextlib import suppress
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from open_webui.internal.db import get_async_session
from open_webui.models.chat_views import ChatViewState, ViewModel, read_bounded_view
from open_webui.models.chats import Chat, Chats
from open_webui.models.files import File
from open_webui.models.users import User
from open_webui.socket.main import sio
from open_webui.utils.auth import get_verified_user
from open_webui.utils.chat_id import is_saved_chat_id
from open_webui.utils.fork_settings import fork_enabled
from pydantic import Field
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError

router = APIRouter(prefix='/drafts')


class Upload(ViewModel):
    id: str = Field(pattern=r'^[a-zA-Z0-9_-]{1,128}$')
    context: Literal['full'] | None = None


class Draft(ViewModel):
    version: int = Field(ge=0, lt=2**53 - 1)
    prompt: str = Field(max_length=100_000)
    files: list[Upload] = Field(max_length=100)


async def draft_key(key: str, user_id: str, user=Depends(get_verified_user), db=Depends(get_async_session)):
    # A cookie can switch accounts underneath an old tab. Never trust its owner hint.
    if user.id != user_id or not fork_enabled(user, 'serverDrafts'):
        raise HTTPException(403)
    await Chats.require_chat_creation_permission(user.id, db=db)
    if key != 'new' and (
        not is_saved_chat_id(key) or not await db.scalar(select(Chat.id).where(Chat.id == key, Chat.user_id == user.id))
    ):
        raise HTTPException(404)
    return user.id, '' if key == 'new' else key


async def uploads(db, owner, refs):
    if not refs:
        return {}
    rows = await db.execute(
        select(File.id, File.filename, File.meta).where(File.user_id == owner, File.id.in_([ref['id'] for ref in refs]))
    )
    # Rehydrate from owned records, never from client-supplied URLs or nested file objects.
    result = {}
    for file_id, name, meta in rows:
        item = {'type': 'file', 'status': 'uploaded', 'url': file_id, 'name': name}
        for field in ('size', 'content_type', 'collection_name'):
            if isinstance((meta or {}).get(field), (str, int)):
                item[field] = meta[field]
        result[file_id] = item
    return result


@router.get('/{key}')
async def get_draft(response: Response, identity=Depends(draft_key), db=Depends(get_async_session)):
    response.headers['Cache-Control'] = 'private, no-store'
    owner, chat_id = identity
    # Namespace the user, not the chat: normal chat deletion removes these rows too.
    row = await db.get(ChatViewState, (f'draft:{owner}', chat_id))
    if not row:
        return {'version': 0, 'prompt': '', 'files': []}
    refs = row.state['files']
    files = await uploads(db, owner, refs)
    return {
        'version': row.updated_at,
        'prompt': row.state['prompt'],
        'files': [{**ref, **files[ref['id']]} for ref in refs if ref['id'] in files],
    }


async def lock_draft_owner(db, owner, chat_id, creating):
    # Start fresh after the request body. Deletion removes view rows BEFORE
    # deleting the parent, so a parent row lock alone can miss its cleanup.
    await db.rollback()
    dialect = db.bind.dialect
    if dialect.name == 'sqlite':
        await db.execute(text('BEGIN IMMEDIATE'))
    elif dialect.name == 'postgresql':
        # Take the normal UPDATE lock before the user row too, in the same order
        # as inserts. Only first inserts need to exclude other view writers.
        table = dialect.identifier_preparer.format_table(ChatViewState.__table__)
        mode = 'SHARE ROW EXCLUSIVE' if creating else 'ROW EXCLUSIVE'
        await db.execute(text(f'LOCK TABLE {table} IN {mode} MODE'))
    # Authentication predates the body. Serialize with settings changes and read
    # the persisted switch, not the request's potentially stale user snapshot.
    row = (await db.execute(select(User.settings).where(User.id == owner).with_for_update())).one_or_none()
    if row is None:
        raise HTTPException(404)
    options = ((row.settings or {}).get('ui') or {}).get('fork')
    if isinstance(options, dict) and options.get('serverDrafts') is False:
        raise HTTPException(403)
    if creating and chat_id and not await db.scalar(
        select(Chat.id).where(Chat.id == chat_id, Chat.user_id == owner).with_for_update()
    ):
        raise HTTPException(404)


@router.put('/{key}')
async def save_draft(request: Request, identity=Depends(draft_key), db=Depends(get_async_session)):
    try:
        draft = Draft.model_validate_json(await read_bounded_view(request))
    except ValueError:
        raise HTTPException(422, 'Invalid draft')

    # updated_at is a logical clock in this namespace. Even an empty draft keeps
    # its revision so a delayed autosave cannot recreate a sent message.
    version = draft.version + 1
    state = draft.model_dump(exclude={'version'}, exclude_none=True)
    owner, chat_id = identity
    user_id = f'draft:{owner}'
    await lock_draft_owner(db, owner, chat_id, creating=not draft.version)
    if len(await uploads(db, owner, state['files'])) != len(draft.files):
        raise HTTPException(422, 'Invalid draft attachments')
    if draft.version:
        result = await db.execute(
            update(ChatViewState)
            .where(
                ChatViewState.user_id == user_id,
                ChatViewState.chat_id == chat_id,
                ChatViewState.updated_at == draft.version,
            )
            .values(state=state, updated_at=version)
        )
        if not result.rowcount:
            raise HTTPException(409)
    else:
        db.add(ChatViewState(user_id=user_id, chat_id=chat_id, state=state, updated_at=version))
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(409)
    # A failed notification must not turn a committed write into an apparent failure.
    with suppress(Exception):
        await sio.emit('draft:changed', {'key': chat_id or 'new', 'version': version}, room=f'user:{owner}')
    return {'version': version}
