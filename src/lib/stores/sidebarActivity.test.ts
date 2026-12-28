import { get, writable } from 'svelte/store';
import { expect, test } from 'vitest';
import { activityFor, createSidebarActivity, filterChats } from './sidebarActivity';

const flush = () => new Promise<void>((resolve) => setImmediate(resolve));
const a = { id: 'a' };

test('a read during an unrelated refresh cannot clear a later completion', async () => {
	const unfinished = { message_id: 'first', status: 'unfinished' as const };
	let release!: () => void;
	let calls = 0;
	const store = createSidebarActivity(async () => {
		const call = ++calls;
		if (call === 2) await new Promise<void>((resolve) => (release = resolve));
		return { a: call <= 2 ? unfinished : { ...unfinished, status: 'completed' as const } };
	}, writable({}));
	store.configure('me');
	store.watch('main', [a]);
	await flush();
	store.refresh();
	await flush();
	store.read('a');
	store.event({
		chat_id: 'a',
		message_id: 'first',
		data: { type: 'chat:completion', data: { done: true } }
	});
	expect(get(store).details.get('a')?.status).toBe('unfinished');
	release();
	await flush();
	expect(calls).toBe(3);
	expect(activityFor(get(store), a)?.status).toBe('completed');
	store.configure(null);
});

test('a read during completion wins over the refresh and replay, but not a new reply', async () => {
	let row = { message_id: 'first', status: 'unfinished' as 'unfinished' | 'completed' };
	const store = createSidebarActivity(async () => ({ a: row }), writable({}));
	store.configure('me');
	store.watch('main', [a]);
	await flush();
	const done = { chat_id: 'a', data: { type: 'chat:completion', data: { done: true } } };
	row = { ...row, status: 'completed' };
	store.event(done);
	store.read('a');
	await flush();
	store.event(done);
	await flush();
	expect(activityFor(get(store), a, true)?.status).toBeNull();
	store.markUnread('a');
	expect(activityFor(get(store), a)?.status).toBe('completed');
	store.read();
	row = { ...row, message_id: 'second' };
	store.event(done);
	await flush();
	expect(activityFor(get(store), a, true)?.status).toBe('completed');
	store.configure(null);
});

test('terminal events invalidate loaded chats in one batch; only the server decides status', async () => {
	const calls: string[][] = [];
	const store = createSidebarActivity(async (ids) => {
		calls.push(ids);
		return calls.length === 1
			? { a: { status: 'unfinished' }, b: { status: 'failed' } }
			: { a: { status: 'completed', queued: 1 }, b: { status: 'interrupted' } };
	}, writable({}));
	store.configure('me');
	store.watch('main', [a, { id: 'b' }]);
	await flush();
	store.event({ chat_id: 'a', data: { type: 'chat:completion', data: { done: false } } });
	store.event({ chat_id: 'other', data: { type: 'chat:message:error' } });
	await flush();
	expect(calls).toEqual([['a', 'b']]);
	store.event({ chat_id: 'a', data: { type: 'chat:message:error' } });
	store.event({ chat_id: 'a', data: { type: 'chat:runs:cancel' } });
	store.event({ chat_id: 'b', data: { type: 'chat:completion', data: { done: true } } });
	expect(get(store).details.get('a')?.status).toBe('unfinished');
	await flush();
	expect(calls[1]).toEqual(['a', 'b']);
	expect(activityFor(get(store), a)?.status).toBe('completed');
	expect(activityFor(get(store), { id: 'b' })?.status).toBe('interrupted');
	store.toggle();
	expect(filterChats(get(store), [a, { id: 'b' }])).toEqual([a]);
	store.configure(null);
});
