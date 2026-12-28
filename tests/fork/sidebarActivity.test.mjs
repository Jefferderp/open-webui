import { test, vi } from 'vitest';
import assert from 'node:assert/strict';
import { get, writable } from 'svelte/store';
import {
	createSidebarActivity,
	activityFor,
	filterChats,
	filterPins,
	clock,
	elapsed
} from '../../src/lib/stores/sidebarActivity.ts';

const flush = () => new Promise((resolve) => setImmediate(resolve));
const event = (type, data, id = 'a') => ({ chat_id: id, data: { type, data } });
test('late failure from an older reply cannot mark the new reply failed', async () => {
	const store = createSidebarActivity(async () => ({ a: { message_id: 'new', status: 'completed' } }), writable({}));
	store.configure('owner');
	store.watch('main', [{ id: 'a' }]);
	await flush();
	store.event({ ...event('chat:active', { active: true }), message_id: 'old' });
	store.event({ ...event('chat:message:error'), message_id: 'old' });
	await flush();
	assert.equal(get(store).details.get('a').status, 'completed');
});

const replyEvent = (message_id, type, data) => ({ ...event(type, data), message_id });

async function watchOne(load, chat = { id: 'a' }) {
	const store = createSidebarActivity(load, writable({}));
	store.configure('me');
	store.watch('main', [chat]);
	await flush();
	return store;
}

test('a new activation never ticks the previous completed reply while its snapshot loads', async () => {
	let row = { message_id: 'old', started: 12, status: 'completed' };
	const store = await watchOne(async () => ({ a: row }));
	const chat = { id: 'a', active: true };
	row = { message_id: 'next', started: 1700000000123, status: 'unfinished' };
	store.event(replyEvent('next', 'chat:active', { active: true }));
	assert.notEqual(activityFor(get(store), chat).started, 12);
	await flush();
	assert.equal(activityFor(get(store), chat).started, 1700000000.123);
	store.configure(null);
});

test('inactive reconciles a missed completion and removes a drained queue from active lists', async () => {
	let row = { message_id: 'reply', started: 12, status: 'unfinished', queued: 1 };
	const store = await watchOne(async () => ({ a: row }));
	const chat = { id: 'a' };
	store.toggle();
	assert.deepEqual(filterChats(get(store), [chat]), [chat]);
	row = { ...row, status: 'completed', queued: 0 };
	store.event(replyEvent('reply', 'chat:active', { active: false }));
	await flush();
	assert.equal(activityFor(get(store), chat, true).status, 'completed');
	assert.deepEqual(filterChats(get(store), [chat]), []);
	assert.deepEqual(filterPins(get(store), [{ type: 'chat', chat }]), []);
	store.configure(null);
});

test('chat:list carries the user message id, not the cached assistant id', async () => {
	let row = { message_id: 'old', status: 'failed' };
	const store = await watchOne(async () => ({ a: row }));
	row = { message_id: 'new', status: 'unfinished', started: 123 };
	store.event(replyEvent('prompt', 'chat:list', { chat_id: 'a' }));
	await flush();
	assert.equal(activityFor(get(store), { id: 'a', active: true }).started, 123);
	store.configure(null);
});

test('replayed completion cannot undo a read; explicit mark unread restores the check', async () => {
	const row = { message_id: 'reply', status: 'unfinished' };
	const store = await watchOne(async () => ({ a: row }));
	row.status = 'completed';
	const done = replyEvent('reply', 'chat:completion', { done: true });
	const status = () => activityFor(get(store), { id: 'a' }).status;
	store.event(done);
	await flush();
	assert.equal(status(), 'completed');
	store.read('a');
	store.event(done);
	await flush();
	assert.equal(status(), null);
	store.event(event('chat:list', { last_read_at: 0 }));
	assert.equal(status(), 'completed');
	store.event(event('chat:list', { last_read_at: 123 }));
	assert.equal(status(), null);
	store.configure(null);
});

test('opening a snapshot completion clears it even if the filtered row was unmounted', async () => {
	const store = await watchOne(async () => ({ a: { message_id: 'reply', status: 'completed' } }));
	store.read('a');
	store.refresh();
	await flush();
	assert.equal(activityFor(get(store), { id: 'a' }, true).status, null);
	store.configure(null);
});

test('folder refresh after a missed read supersedes the live unread flag', async () => {
	const chat = { id: 'a', updated_at: 40, last_read_at: 20 };
	const row = { message_id: 'reply', status: 'unfinished' };
	const store = await watchOne(async () => ({ a: row }), chat);
	row.status = 'completed';
	store.event(replyEvent('reply', 'chat:completion', { done: true }));
	store.watch('main', [{ ...chat, last_read_at: 40 }]);
	await flush();
	assert.equal(activityFor(get(store), chat).status, null);
	store.configure(null);
});

test('a changed native row recovers missed runs without polling unchanged lists', async () => {
	let loads = 0;
	const chat = { id: 'a', updated_at: 40 };
	const store = await watchOne(async () => {
		loads++;
		return { a: loads === 1 ? { status: 'failed' } : { status: 'unfinished', started: 42 } };
	}, chat);
	const active = { ...chat, active: true, updated_at: 42 };
	store.watch('main', [active]);
	await flush();
	assert.equal(activityFor(get(store), active).started, 42);
	store.watch('main', [{ ...active }]);
	await flush();
	assert.equal(loads, 2);
	store.configure(null);
});

test('a native stop without an updated_at change still recovers a missed terminal event', async () => {
	let row = { message_id: 'a1', status: 'unfinished', started: 42 };
	const chat = { id: 'a', updated_at: 42, active: true };
	const store = await watchOne(async () => ({ a: row }), chat);
	row = { ...row, status: 'failed' };
	store.watch('main', [{ ...chat, active: false }]);
	await flush();
	assert.equal(activityFor(get(store), { id: 'a' }).status, 'failed');
	store.configure(null);
});

test('completion racing a queue refresh does not lose the queue or overwrite the completion', async () => {
	let resolve;
	let calls = 0;
	const row = { message_id: 'reply', status: 'unfinished' };
	const store = await watchOne(async () => {
		calls++;
		if (calls === 1) return { a: row };
		if (calls === 2) return new Promise((finish) => (resolve = finish));
		return { a: { ...row, status: 'completed', queued: 2 } };
	});
	store.event(event('chat:queue:changed'));
	await flush();
	store.event(replyEvent('reply', 'chat:completion', { done: true }));
	resolve({ a: { ...row, queued: 2 } });
	await flush();
	const detail = activityFor(get(store), { id: 'a' });
	assert.equal(detail.status, 'completed');
	assert.equal(detail.queued, 2);
	store.configure(null);
});

const chats = [
	{ id: 'a', active: true },
	{ id: 'b' },
	{ id: 'c', pending_approval: true },
	{ id: 'd' }
];

test('off skips bootstrap, reload and reconnect; on deduplicates across lists and handles queue changes', async () => {
	const requests = [];
	let queued = 2;
	const local = writable({});
	const store = createSidebarActivity(async (ids) => {
		requests.push(ids);
		return { a: { started: 123, status: 'unfinished', queued }, b: { status: 'failed' } };
	}, local);
	store.watch('main', chats);
	store.event(event('chat:reload'));
	store.refresh();
	await flush();
	assert.deepEqual(requests, []);
	store.configure('user');
	store.watch('main', chats);
	store.watch('pins', chats.slice(0, 2));
	await flush();
	assert.deepEqual(requests, [['a', 'b', 'c', 'd']]);
	assert.equal(activityFor(get(store), chats[0]).started, 123);
	assert.equal(activityFor(get(store), chats[0]).queued, 2);
	assert.equal(activityFor(get(store), { id: 'a' }).status, 'interrupted');
	store.toggle();
	const note = { type: 'note', id: 'note' };
	const pins = [note, ...chats.map((chat) => ({ type: 'chat', chat }))];
	assert.deepEqual(filterPins(get(store), pins), [note, pins[1], pins[3]]);
	local.set({ d: [{}], a: [{}] });
	assert.deepEqual(filterChats(get(store), chats), [chats[0], chats[2], chats[3]]);
	assert.equal(activityFor(get(store), chats[0]).queued, 3);
	queued = 0;
	store.event(event('chat:reload'));
	store.event(event('chat:reload'));
	await flush();
	assert.deepEqual(requests[1], ['a']);
	assert.equal(requests.length, 2);
	assert.equal(activityFor(get(store), chats[0]).queued, 1);
	store.configure(null);
	store.refresh();
	store.event(event('chat:reload'));
	await flush();
	assert.equal(requests.length, 2);
	assert.equal(filterChats(get(store), chats), chats);
	assert.equal(filterPins(get(store), pins), pins);
	assert.equal(activityFor(get(store), chats[0]), null);
});

test('live terminal states survive stale bootstrap, reset on retry, and read clears completion', async () => {
	let finish;
	const store = createSidebarActivity(
		() => new Promise((resolve) => (finish = resolve)),
		writable({})
	);
	store.configure('me');
	store.watch('main', chats);
	await flush();
	const status = (unread = false) => activityFor(get(store), { id: 'a' }, unread).status;
	store.event(event('chat:message:error'));
	store.event(event('chat:active', { active: false }));
	finish({ a: { status: 'completed' } });
	await flush();
	assert.notEqual(status(true), 'completed');
	finish({ a: { status: 'failed' } });
	await flush();
	assert.equal(status(true), 'failed');
	store.event(event('chat:active', { active: true }));
	store.event(event('chat:runs:cancel'));
	await flush();
	finish({ a: { status: 'interrupted' } });
	await flush();
	assert.equal(status(true), 'interrupted');
	store.event(event('chat:active', { active: true }));
	await flush();
	finish({ a: { status: 'unfinished', message_id: 'retry' } });
	await flush();
	store.event(event('chat:completion', { done: true }));
	await flush();
	finish({ a: { status: 'completed', message_id: 'retry' } });
	await flush();
	assert.equal(status(), 'completed');
	store.read('a');
	assert.equal(status(), null);
	store.configure(null);
});

test('missing token accounting does not interrupt a finished reply', async () => {
	let row = {};
	const store = await watchOne(async () => ({ a: row }));
	row = { status: 'completed' };
	store.event(event('chat:completion', { done: true, usage: { incomplete: true } }));
	await flush();
	assert.equal(activityFor(get(store), { id: 'a' }, true).status, 'completed');
	store.configure(null);
});

test('new turn replaces interrupted time, incomplete replies never show a success check', async () => {
	let row = { started: 12, status: 'unfinished', message_id: 'old' };
	const store = await watchOne(async () => ({ a: row }));
	row = { ...row, started: 42, message_id: 'new' };
	const start = { ...event('chat:active', { active: true }), message_id: 'new' };
	store.event(start);
	await flush();
	const started = activityFor(get(store), chats[0]).started;
	assert.equal(started, 42);
	store.event(start);
	await flush();
	assert.equal(activityFor(get(store), chats[0]).started, started);
	row.status = 'interrupted';
	store.event(event('chat:completion', { done: true, interrupted: true }));
	await flush();
	assert.equal(activityFor(get(store), { id: 'a' }, true).status, 'interrupted');
	store.configure(null);
});

test('reconnect reconciles only loaded ids, stale responses cannot cross accounts', async () => {
	const requests = [];
	const store = createSidebarActivity(
		(ids, signal) => new Promise((resolve) => requests.push({ ids, signal, resolve })),
		writable({})
	);
	store.configure('me');
	store.watch('main', chats);
	store.watch('folder:1', [{ id: 'd' }, { id: 'f' }]);
	await flush();
	requests[0].resolve({ f: { status: 'completed' }, a: { status: 'failed' } });
	await flush();
	assert.equal(activityFor(get(store), { id: 'f' }, true).status, 'completed');
	assert.equal(activityFor(get(store), { id: 'f' }, false).status, null);
	store.watch('folder:1', null);
	store.refresh();
	await flush();
	assert.deepEqual(requests[1].ids, ['a', 'b', 'c', 'd']);
	store.configure(null);
	assert.ok(requests[1].signal.aborted);
	store.configure('other');
	store.watch('main', chats);
	requests[1].resolve({ a: { status: 'failed' } });
	await flush();
	assert.equal(activityFor(get(store), { id: 'a' }).status, null);
	store.configure(null);
});

test('clock starts on first generating row only, releases last timer and formats elapsed time', () => {
	vi.useFakeTimers();
	try {
		assert.equal(vi.getTimerCount(), 0);
		const first = clock.subscribe(() => {});
		const second = clock.subscribe(() => {});
		assert.equal(vi.getTimerCount(), 1);
		first();
		assert.equal(vi.getTimerCount(), 1);
		second();
		assert.equal(vi.getTimerCount(), 0);
	} finally {
		vi.useRealTimers();
	}
	assert.equal(elapsed(123, 198), '1:15');
	assert.equal(elapsed(200, 198), '0:00');
});
