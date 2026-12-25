// node --experimental-strip-types --test tests/fork/sidebarActivity.test.mjs
import test from 'node:test';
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
	assert.equal(get(store).details.get('a').status, 'completed');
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
	assert.equal(status(true), 'failed');
	store.event(event('chat:active', { active: true }));
	store.event(event('chat:runs:cancel'));
	assert.equal(status(true), 'interrupted');
	store.event(event('chat:active', { active: true }));
	store.event(event('chat:completion', { done: true }));
	assert.equal(status(), 'completed');
	store.read('a');
	assert.equal(status(), null);
	store.configure(null);
});

test('new turn replaces interrupted time, incomplete replies never show a success check', async () => {
	const store = createSidebarActivity(
		async () => ({ a: { started: 12, status: 'unfinished', message_id: 'old' } }),
		writable({})
	);
	store.configure('me');
	store.watch('main', chats);
	await flush();
	const start = { ...event('chat:active', { active: true }), message_id: 'new' };
	store.event(start);
	const started = activityFor(get(store), chats[0]).started;
	assert.ok(started > 12);
	store.event(start);
	assert.equal(activityFor(get(store), chats[0]).started, started);
	store.event(event('chat:completion', { done: true, usage: { incomplete: true } }));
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

test('clock starts on first generating row only, releases last timer and formats elapsed time', (t) => {
	const timer = t.mock.method(globalThis, 'setInterval', () => 42);
	const clear = t.mock.method(globalThis, 'clearInterval', () => {});
	assert.equal(timer.mock.callCount(), 0);
	const first = clock.subscribe(() => {}),
		second = clock.subscribe(() => {});
	assert.equal(timer.mock.callCount(), 1);
	first();
	assert.equal(clear.mock.callCount(), 0);
	second();
	assert.equal(clear.mock.callCount(), 1);
	assert.equal(elapsed(123, 198), '1:15');
	assert.equal(elapsed(200, 198), '0:00');
});
