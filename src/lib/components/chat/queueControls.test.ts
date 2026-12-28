import { afterEach, describe, expect, it, vi } from 'vitest';
import { mergeLiveReply, serverQueue, updateQueue, reconcileQueueRefresh } from './queueControls';

describe('queue reload racing a streamed delta', () => {
	const live = {
		role: 'assistant', content: 'newer text', childrenIds: ['removed', 'local'],
		meta: { run_id: 'r', queue_paused: true }
	};
	const loaded = { role: 'assistant', content: 'old', childrenIds: ['remote'], meta: { run_id: 'r' } };

	it('takes server children and resume state without losing a new local child or token', () => {
		const result = mergeLiveReply(loaded, live, ['removed']);
		expect(result.childrenIds).toEqual(['remote', 'local']);
		expect(result.content).toBe('newer text');
		expect(result.meta.queue_paused).not.toBe(true);
		expect(live.meta.queue_paused).toBe(true);
	});

	it.each([true, false])('keeps server pause=%s when a terminal event races the reload', (paused) => {
		const terminal = { ...loaded, done: true, meta: { queue_paused: paused } };
		const result = mergeLiveReply(terminal, { ...live, done: true, meta: { queue_paused: !paused } });
		expect(result.meta.queue_paused).toBe(paused);
		expect(result.content).toBe('newer text');
	});

	it('keeps a remote pause and does not duplicate an acknowledged child', () => {
		const paused = { ...loaded, childrenIds: ['local'], meta: { queue_paused: true } };
		const result = mergeLiveReply(paused, { ...live, meta: {} }, ['removed']);
		expect(result.meta.queue_paused).toBe(true);
		expect(result.childrenIds).toEqual(['local']);
	});
});

describe('disconnected queue reconciliation', () => {
	const queue = { chatId: 'c', parentId: 'a', confirmed: true, ids: ['p'] };
	const messages = { a: { done: true }, u: { parentId: 'a' }, b: { parentId: 'u' } };
	const snapshot = { currentId: 'b', messages };
	it('follows a consumed queue and reconciles removal under the same parent', () => {
		expect(reconcileQueueRefresh(queue, queue, snapshot)).toBe(true);
		expect(reconcileQueueRefresh(queue, queue, { ...snapshot, currentId: 'a' })).toBe(true);
	});
	it('reconciles a remote clear during generation and a POST acknowledged before disconnect', () => {
		const running = { currentId: 'a', messages: { a: { done: false } } };
		expect(reconcileQueueRefresh(queue, queue, running)).toBe(true);
		const acknowledged = { ...queue, confirmed: false, acknowledged: true };
		expect(reconcileQueueRefresh(acknowledged, acknowledged, snapshot)).toBe(true);
		expect(reconcileQueueRefresh({ ...queue, confirmed: false }, acknowledged, snapshot)).toBe(false);
	});
	it('refreshes an edited queue even when count and pause state are unchanged', () => {
		const before = { ...queue, revision: 3 };
		const remote = { currentId: 'a', messages: { a: { done: false, meta: { queue_revision: 4 } }, p: { parentId: 'a' } } };
		expect(reconcileQueueRefresh(before, before, remote)).toBe(true);
		const merged = mergeLiveReply(remote.messages.a, { meta: { queue_revision: 3 } });
		expect(merged.meta.queue_revision).toBe(4);
	});
	it('resyncs a missed pause even before the first enqueue', () => {
		const empty = { ...queue, ids: [], paused: false };
		const running = { currentId: 'a', messages: { a: { done: false, meta: { queue_paused: true } } } };
		expect(reconcileQueueRefresh(empty, empty, running)).toBe(true);
		expect(reconcileQueueRefresh(empty, empty, snapshot)).toBe(false);
	});
	it('does not replace a newer local edit or pause with a stale GET', () => {
		const before = { ...queue, revision: 1, paused: true };
		expect(reconcileQueueRefresh(before, { ...before, revision: 2 }, snapshot)).toBe(false);
		expect(reconcileQueueRefresh(before, { ...before, paused: false }, snapshot)).toBe(false);
	});
	it('never follows an unrelated branch, a cycle, or a new local send', () => {
		expect(reconcileQueueRefresh(queue, queue, { currentId: 'b', messages: { ...messages, b: { parentId: 'b' } } })).toBe(false);
		expect(reconcileQueueRefresh(queue, queue, { currentId: 'u', messages: { ...messages, u: { parentId: 'other' } } })).toBe(false);
		expect(reconcileQueueRefresh(queue, { ...queue, confirmed: false }, snapshot)).toBe(false);
		expect(reconcileQueueRefresh(queue, { ...queue, ids: ['p', 'optimistic'] }, snapshot)).toBe(false);
		expect(reconcileQueueRefresh(queue, null, snapshot)).toBe(false);
		expect(reconcileQueueRefresh(null, queue, snapshot)).toBe(false);
	});
});

afterEach(() => {
	vi.unstubAllGlobals();
});

function setup(status = 200, paused = false) {
	const queue = serverQueue(context)!;
	const post = vi.fn(async (_url: string, _init: RequestInit) =>
		Response.json({ paused }, { status })
	);
	vi.stubGlobal('fetch', post);
	const api = {
		token: 'token',
		current: () => queue,
		stop: vi.fn(),
		reload: vi.fn(),
		error: vi.fn()
	};
	return { queue, post, api, body: () => JSON.parse(String(post.mock.calls.at(-1)?.[1].body)) };
}

describe('queue actions', () => {
	it('rejects resume locally when the reviewed turn has since finished', async () => {
		const { queue, api, post } = setup();
		const reviewed = { ...queue, paused: true, running: true };
		api.current = () => ({ ...reviewed, running: false });
		expect(await updateQueue(reviewed, { action: 'resume' }, api)).toBe(false);
		expect(post).not.toHaveBeenCalled();
		expect(api.error).toHaveBeenCalledOnce();
	});

	it.each([
		['c', 0, ['c', 'b', 'a']],
		['a', 0, ['a', 'b', 'c']],
		['a', 2, ['b', 'c', 'a']],
		['b', 2, ['a', 'c', 'b']]
	] as const)('moves %s to index %i without mutating or stopping', async (id, to, order) => {
		const { queue, post, api, body } = setup();
		await updateQueue(queue, { action: 'move', id, to }, api);
		expect(post).toHaveBeenCalledWith(
			'/api/v1/chats/chat/queue',
			expect.objectContaining({
				method: 'POST',
				headers: expect.objectContaining({ Authorization: 'Bearer token' })
			})
		);
		expect(body()).toEqual({ parent_id: 'reply', ids: ['b', 'a', 'c'], expected_revision: 0, action: 'reorder', order });
		expect(queue.ids).toEqual(['b', 'a', 'c']);
		expect(api.stop).not.toHaveBeenCalled();
	});

	it('sends only text and identity for edits, checks original order for all actions', async () => {
		const { queue, api, body } = setup();
		for (const change of [
			{ action: 'edit', message_id: 'c', expected_content: 'old', content: 'new\ntext' },
			{ action: 'clear' },
			{ action: 'pause' },
			{ action: 'resume' }
		] as const) {
			await updateQueue(queue, change, api);
			expect(body()).toEqual({
				parent_id: 'reply',
				ids: ['b', 'a', 'c'],
				...change,
				...(change.action === 'resume' ? { expected_done: !queue.running } : {}),
				expected_revision: 0
			});
		}
		expect(api.stop).not.toHaveBeenCalled();
	});

	it('binds clear and resume to the reviewed versions even before the first edit', async () => {
		const { queue, api, body, post } = setup();
		const updated = serverQueue({
			...context,
			reply: { ...context.reply, meta: { queue_revision: 2 } }
		})!;
		await updateQueue(queue, { action: 'clear' }, api);
		expect(body().expected_revision).toBe(0);
		api.current = () => updated;
		expect(await updateQueue(queue, { action: 'resume' }, api)).toBe(false);
		expect(post).toHaveBeenCalledTimes(1);
		await updateQueue(updated, { action: 'resume' }, api);
		expect(body().expected_revision).toBe(2);
	});

	it('explains why a blocked resume did not start a turn', async () => {
		const { queue, api } = setup(200, true);
		expect(await updateQueue(queue, { action: 'resume' }, api)).toBe(false);
		expect(api.error).toHaveBeenCalledWith(expect.stringMatching(/approval/i));
		expect(api.reload).toHaveBeenCalledOnce();
	});

	it('guards editor saves against another device resuming first', async () => {
		const { queue, api, body } = setup();
		await updateQueue(
			{ ...queue, paused: true },
			{
				action: 'edit',
				message_id: 'a',
				expected_content: 'old',
				content: 'draft'
			},
			api
		);
		expect(body().require_paused).toBe(true);
	});

	it('requires pause confirmation before allowing inline editing', async () => {
		const { queue, api } = setup(200, false);
		expect(await updateQueue(queue, { action: 'pause' }, api)).toBe(false);
		expect(api.error).toHaveBeenCalled();
	});

	it('checks revisions for individual removals', async () => {
		const { queue, api, body } = setup();
		await updateQueue(queue, { action: 'remove', message_id: 'c' }, api);
		expect(body().expected_revision).toBe(0);
	});

	it('pauses without cancelling the original reply', async () => {
		const { queue, api, body } = setup(200, true);
		expect(await updateQueue(queue, { action: 'pause' }, api)).toBe(true);
		expect(body()).toEqual({ parent_id: 'reply', ids: queue.ids, expected_revision: 0, action: 'pause' });
		expect(api.stop).not.toHaveBeenCalled();
	});

	it('does not stop on failed or unconfirmed pause', async () => {
		for (const status of [200, 403, 500]) {
			const { queue, api } = setup(status, false);
			expect(await updateQueue(queue, { action: 'pause' }, api)).toBe(false);
			expect(api.error).toHaveBeenCalled();
			expect(api.stop).not.toHaveBeenCalled();
		}
	});

	it('reports conflicts and reloads without stopping or retrying', async () => {
		const { queue, post, api } = setup(409);
		expect(await updateQueue(queue, { action: 'resume' }, api)).toBe(false);
		expect(post).toHaveBeenCalledTimes(1);
		expect(api.error).toHaveBeenCalled();
		expect(api.reload).toHaveBeenCalledTimes(1);
		expect(api.stop).not.toHaveBeenCalled();
	});

	it('discards obsolete drags and late responses after navigation', async () => {
		const { queue, post, api } = setup(200, true);
		api.current = () => ({ ...queue, ids: ['new'] });
		await updateQueue(queue, { action: 'move', id: 'c', to: 0 }, api);
		expect(post).not.toHaveBeenCalled();
		api.current = () => queue;
		const done = updateQueue(queue, { action: 'pause' }, api);
		api.current = () => ({ ...queue, parentId: 'next' });
		expect(await done).toBe(false);
		expect(api.reload).not.toHaveBeenCalled();
	});
});

const context = {
	enabled: true,
	chatId: 'chat',
	chat: { id: 'chat', user_id: 'me' },
	userId: 'me',
	reply: { id: 'reply', role: 'assistant', done: false },
	pending: ['b', 'a', 'c'].map((id, i) => ({
		id,
		role: 'user',
		parentId: 'reply',
		user_id: 'me',
		meta: { status: 'pending', queue_position: i + 1 }
	}))
};

describe('server queue controls', () => {
	it.each(['7', true, -1, 1.5, Number.MAX_SAFE_INTEGER + 1])(
		'treats imported assistant revision %s as zero', (queue_revision) => {
			const reply = { ...context.reply, meta: { queue_revision } };
			const queue = serverQueue({ ...context, reply, pending: [] })!;
			expect(queue.revision).toBe(0);
			expect(mergeLiveReply(reply, { meta: { queue_revision: 2 } }).meta.queue_revision).toBe(0);
			expect(reconcileQueueRefresh(queue, queue, {
				currentId: reply.id, messages: { [reply.id]: reply }
			})).toBe(false);
		}
	);

	it('warns that remote tools may still be running after cancellation, not ordinary pause', () => {
		const reply = { ...context.reply, done: true, meta: { queue_paused: true } };
		expect(serverQueue({ ...context, reply })?.cancelled).toBeFalsy();
		const stopped = { ...reply, meta: { ...reply.meta, queue_cancelled: true } };
		expect(serverQueue({ ...context, reply: stopped })?.cancelled).toBe(true);
	});
	it('uses only ordered persisted pending IDs and supports pausing before the first enqueue', () => {
		expect(serverQueue(context)).toEqual({
			chatId: 'chat',
			parentId: 'reply',
			ids: ['b', 'a', 'c'],
			revision: 0,
			confirmed: true,
			running: true,
			paused: false
		});
		expect(serverQueue({ ...context, pending: [] })?.ids).toEqual([]);
		const reply = { ...context.reply, done: true };
		expect(serverQueue({ ...context, pending: [], reply })).toBeNull();
		expect(
			serverQueue({ ...context, pending: [], reply: { ...reply, meta: { queue_paused: true } } })
				?.paused
		).toBe(true);
	});

	it('keeps the same reply and edited row mounted through optimistic enqueue', async () => {
		const { queue, api, post } = setup(200, true);
		const staged = { ...context.pending[0], id: 'new', meta: {} };
		const pending = [staged, ...context.pending];
		const optimistic = serverQueue({ ...context, pending })!;
		expect(optimistic).toMatchObject({
			chatId: queue.chatId,
			parentId: queue.parentId,
			ids: ['new', ...queue.ids],
			confirmed: false
		});
		expect(serverQueue({ ...context, pending: [staged] })?.confirmed).toBe(false);
		expect(serverQueue({ ...context, pending, enabled: false })).toBeNull();

		const confirmed = { ...queue, ids: optimistic.ids };
		api.current = () => optimistic;
		expect(await updateQueue(confirmed, { action: 'remove', message_id: 'new' }, api)).toBe(false);
		api.current = () => confirmed;
		expect(await updateQueue(optimistic, { action: 'clear' }, api)).toBe(false);
		expect(post).not.toHaveBeenCalled();

		const pause = updateQueue(confirmed, { action: 'pause' }, api);
		api.current = () => optimistic;
		expect(await pause).toBe(false);
		expect(api.stop).not.toHaveBeenCalled();
		expect(api.reload).not.toHaveBeenCalled();
	});

	it('accepts legacy rows without positions only when loaded from the server', () => {
		const legacy = { ...context.pending[0], meta: {} };
		const pending = [legacy, ...context.pending.slice(1)];
		const saved = new WeakSet([legacy.meta]);
		expect(serverQueue({ ...context, pending, saved })?.confirmed).toBe(true);
		expect(serverQueue({ ...context, pending })?.confirmed).toBe(false);
	});

	it('excludes disabled, unsaved, shared and local queues', () => {
		for (const chatId of ['', 'local:x', 'temporary:x', 'channel:x', 'folder:x']) {
			expect(serverQueue({ ...context, chatId, chat: { ...context.chat, id: chatId } })).toBeNull();
		}
		for (const change of [
			{ enabled: false },
			{ chat: null },
			{ chatId: 'switching' },
			{ userId: 'other' },
			{ reply: { ...context.reply, role: 'user' } },
			{ reply: { ...context.reply, user_id: 'other' } },
			{ pending: [{ ...context.pending[0], user_id: 'other' }] },
			{ pending: [{ ...context.pending[0], parentId: 'other' }] }
		])
			expect(serverQueue({ ...context, ...change })).toBeNull();
	});
});
