import { afterEach, describe, expect, it, vi } from 'vitest';
import { serverQueue, updateQueue } from './queueControls';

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
		expect(body()).toEqual({ parent_id: 'reply', ids: ['b', 'a', 'c'], action: 'reorder', order });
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
			expect(body()).toEqual({ parent_id: 'reply', ids: ['b', 'a', 'c'], ...change });
		}
		expect(api.stop).not.toHaveBeenCalled();
	});

	it('only stops the original reply after confirmed pause', async () => {
		const { queue, api, body } = setup(200, true);
		const done = updateQueue(queue, { action: 'stop-pause' }, api);
		expect(api.stop).not.toHaveBeenCalled();
		await done;
		expect(body()).toEqual({ parent_id: 'reply', ids: queue.ids, action: 'pause' });
		expect(api.stop).toHaveBeenCalledWith(false, 'reply');
	});

	it('does not stop on failed or unconfirmed pause', async () => {
		for (const status of [200, 403, 500]) {
			const { queue, api } = setup(status, false);
			expect(await updateQueue(queue, { action: 'stop-pause' }, api)).toBe(false);
			expect(api.error).toHaveBeenCalled();
			expect(api.stop).not.toHaveBeenCalled();
		}
	});

	it('reports conflicts and reloads without stopping or retrying', async () => {
		const { queue, post, api } = setup(409);
		expect(await updateQueue(queue, { action: 'stop-pause' }, api)).toBe(false);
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
		const done = updateQueue(queue, { action: 'stop-pause' }, api);
		api.current = () => ({ ...queue, parentId: 'next' });
		await done;
		expect(api.stop).not.toHaveBeenCalled();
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
	it('uses only ordered persisted pending IDs and supports pausing before the first enqueue', () => {
		expect(serverQueue(context)).toEqual({
			chatId: 'chat',
			parentId: 'reply',
			ids: ['b', 'a', 'c'],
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

	it('excludes disabled, unsaved, shared, local and unconfirmed queues', () => {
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
			{ pending: [{ ...context.pending[0], meta: {} }] },
			{ pending: [{ ...context.pending[0], parentId: 'other' }] }
		])
			expect(serverQueue({ ...context, ...change })).toBeNull();
	});
});
