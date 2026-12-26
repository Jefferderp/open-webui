import assert from 'node:assert/strict';
import { test } from 'vitest';
import { draftSync, draftStorage } from '../../src/lib/components/chat/drafts.ts';

const noop = () => {};
const row = (prompt, version = 3) => ({ version, prompt, files: [] });

test('expiry during live recovery restores the cleared checkpoint for the current owner', async () => {
	const data = new Map(), store = memoryStorage(data);
	const open = (text) => draftStorage('a', 'chat-input', store, text);
	const gate = Promise.withResolvers();
	const sync = draftSync(() => gate.promise, noop, noop, () => true, open('A'));
	const read = sync.refresh();
	sync.change('AB', []);
	data.clear();
	sync.close(false, true);
	gate.reject(401);
	await read;
	assert.equal(open().local, 'AB');
});

test('typing before initial GET retains both existing unresolved alternatives across reload', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	open().savePair('A', 'B');
	const gate = Promise.withResolvers();
	const reviews = [];
	const sync = draftSync(() => gate.promise, noop, noop, () => true, {
		...open(), review: (...choices) => reviews.push(choices)
	});
	const read = sync.refresh();
	sync.change('', []);
	sync.change('C', []);
	gate.resolve(row('D'));
	await read;
	assert.deepEqual(reviews, [[row('D'), 'C', 'B', 'A']]);
	const restored = open();
	assert.deepEqual([restored.local, restored.saved, restored.off], ['C', 'B', 'A']);
});

test('a second GET rejecting after review opens cannot freeze the recovery dialog', async () => {
	const store = memoryStorage();
	const gates = [Promise.withResolvers(), Promise.withResolvers()];
	let n = 0;
	const applied = [];
	const sync = draftSync(() => gates[n++].promise, d => applied.push(d.prompt), noop,
		() => true, draftStorage('a', 'chat-input', store, 'A'));
	const first = sync.refresh(), second = sync.refresh();
	gates[0].resolve(row('B'));
	await first;
	gates[1].reject(403);
	await second;
	await sync.resolve('server');
	assert.deepEqual(applied, ['B']);
});

function memoryStorage(data = new Map()) {
	return {
		getItem: (k) => data.get(k) ?? null,
		setItem: (k, v) => data.set(k, v),
		removeItem: (k) => data.delete(k)
	};
}

test.each(['before', 'after'])('OFF clear %s debounce survives re-enable and delayed GET', async (when) => {
	const store = memoryStorage();
	const open = (live) => draftStorage('a', 'chat-input', store, live);
	store.setItem(open().inputKey, JSON.stringify({ prompt: when === 'before' ? 'A' : '' }));
	const gate = Promise.withResolvers();
	const writes = [], applied = [], reviews = [];
	const sync = draftSync(async (body) => {
		if (!body) return gate.promise;
		writes.push(body);
		return row(body.prompt, 4);
	}, (d) => applied.push(d.prompt), assert.fail, () => true, {
		...open(''), review: (remote, local) => reviews.push([remote, local])
	});
	const reading = sync.refresh();
	sync.change('', []);
	gate.resolve(row('A'));
	await reading;
	await sync.flush();
	assert.deepEqual(applied, []);
	assert.deepEqual(writes, []);
	assert.deepEqual(reviews, [[row('A'), '']]);
	assert.equal(open().local, '');
	await sync.resolve('local');
	assert.deepEqual(writes, [row('')]);
	assert.equal(open().local, undefined);
});

test.each([200, 401, 403, 409])('closed recovery PUT (%s) cannot replace newer local text', async (status) => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const first = draftSync(async (body) => body ? gate.promise : row('server'), noop, noop,
		() => true, draftStorage('a', 'chat-input', store, 'original'));
	await first.refresh();
	const write = first.resolve('local');
	first.close(true);
	const second = draftSync(async () => row('server'), noop, assert.fail, () => true, open());
	second.change('', []);
	second.change('new writing', []);
	await second.refresh();
	if (status === 200) gate.resolve(row('original', 4));
	else gate.reject(status);
	await write;
	assert.equal(open().local, 'new writing');
	assert.equal(open().saved, 'original');
	second.close(false);
});

test.each([false, true])('overlapping navigation failures retain newest text (newest first: %s)', async (reverse) => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const attempts = [];
	for (const text of ['first', 'second']) {
		const gate = Promise.withResolvers();
		const recovery = open();
		let writing = false;
		const sync = draftSync(async (body) => {
			if (!body) return row('server');
			writing = true;
			return gate.promise;
		}, noop, noop, () => true, recovery);
		await sync.refresh();
		sync.change(text, []);
		// If navigation exposed the first checkpoint, explicitly choose the new text.
		const write = recovery.local !== undefined ? sync.resolve('local') : sync.flush();
		assert.ok(writing);
		sync.close(true);
		attempts.push(async () => { gate.reject(503); await write; });
	}
	for (const fail of reverse ? attempts.reverse() : attempts) await fail();
	assert.equal(open().local, 'second');
});

test('an explicitly cleared draft survives a failed navigation flush', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const sync = draftSync(async (body) => body ? gate.promise : row('server'), noop, noop, () => true, open());
	await sync.refresh();
	sync.change('', []);
	const write = sync.flush();
	sync.close(true);
	gate.reject(503);
	await write;
	assert.equal(open().local, '');
});

test('late success cannot delete newer OFF-mode text after resolving a draft', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const sync = draftSync(async (body) => body ? gate.promise : row('server'), noop, assert.fail,
		() => true, draftStorage('a', 'chat-input', store, 'before'));
	await sync.refresh();
	const resolving = sync.resolve('local');
	sync.close(true);
	store.setItem(open().inputKey, JSON.stringify({ prompt: 'newer OFF edit' }));
	gate.resolve(row('before', 4));
	await resolving;
	assert.equal(open().local, 'newer OFF edit');
});

test.each([503, new TypeError('offline')])('last draft flush fails after navigating away: %s', async (error) => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const sync = draftSync(async (body) => body ? gate.promise : row('server'), noop, noop, () => true, open());
	await sync.refresh();
	sync.change('last unsent edit', []);
	const write = sync.flush();
	sync.close(true);
	gate.reject(error);
	await write;
	assert.equal(open().local, 'last unsent edit');
});

test('older successful recovery cannot disable saves in a reopened composer', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const first = draftSync(async body => body ? gate.promise : row('server'), noop, assert.fail,
		() => true, draftStorage('a', 'chat-input', store, 'original'));
	await first.refresh();
	const writing = first.resolve('local');
	first.close(true);
	const second = draftSync(async () => row('server'), noop, assert.fail, () => true, open());
	second.change('', []);
	gate.resolve(row('original', 4));
	await writing;
	second.change('new writing', []);
	assert.equal(open().local, 'new writing');
	assert.equal(open().saved, 'original');
	second.close(false);
});

test('account teardown during re-enable cannot uncover stale pre-debounce OFF text', async () => {
	const store = memoryStorage();
	const open = (live) => draftStorage('a', 'chat-input', store, live);
	store.setItem(open().inputKey, JSON.stringify({ prompt: 'A' }));
	const gate = Promise.withResolvers();
	const sync = draftSync(() => gate.promise, assert.fail, noop, () => true, open(''));
	const reading = sync.refresh();
	sync.change('', []);
	gate.reject(403);
	await reading;
	sync.close(false, true);
	assert.equal(open().local, '');
	assert.equal(open().saved, undefined);
});

test.each([401, 403])('expired clear remains available for review after %i', async status => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const sync = draftSync(async body => {
		if (body) throw status;
		return row('previous');
	}, noop, noop, () => true, open());
	await sync.refresh();
	sync.change('', []);
	await sync.flush();
	sync.close(false, true);
	assert.equal(open().local, '');
});

test('live re-enable keeps both unresolved copies alongside current text', () => {
	const store = memoryStorage();
	const open = live => draftStorage('a', 'chat-input', store, live);
	open().savePair('B', 'A');
	store.setItem(open().inputKey, JSON.stringify({prompt:'stale'}));
	for (const recovery of [open('C'), open()]) {
		assert.deepEqual(new Set([recovery.local, recovery.saved, recovery.off]), new Set(['A', 'B', 'C']));
		assert.equal(recovery.local, 'C');
	}
});

test('only this owner and chat see OFF input or recovery; ignore unowned legacy data', () => {
	const data = new Map([['chat-input', JSON.stringify({ prompt: 'unowned' })]]);
	const store = memoryStorage(data);
	const open = (owner = 'a', key = 'chat-input') => draftStorage(owner, key, store);
	const a = open();
	assert.equal(a.local, undefined);
	store.setItem(a.inputKey, JSON.stringify({ prompt: 'off', files: [{ url: 'private' }] }));
	assert.equal(open().local, 'off');
	assert.equal(open('b').local, undefined);
	assert.equal(open('a', 'chat-input-saved').local, undefined);
	open('b').discard();
	assert.equal(open().local, 'off');
	a.save('expired');
	assert.equal(open().local, 'expired');
	assert.equal(open('b').local, undefined);
	open().discard();
	assert.equal(open().local, undefined);
	assert.equal(data.size, 1);
});

test.each([409, 503])('%i after explicit recovery keeps text, never rebases or retries', async (failure) => {
	const saved = [], writes = [];
	const sync = draftSync(async (body) => {
		if (!body) return row('other');
		writes.push(body);
		throw failure;
	}, noop, noop, () => true, { local: 'mine', review: noop, save: (s) => saved.push(s), discard: assert.fail });
	await sync.refresh();
	await sync.resolve('local');
	await sync.refresh();
	await sync.resolve('local');
	assert.deepEqual(writes, [row('mine')]);
	assert.deepEqual(saved, ['mine']);
});

test.each([401, 403])('late %i from a closed editor cannot replace reopened recovery', async (status) => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	open().save('A');
	const gate = Promise.withResolvers();
	const first = draftSync(() => gate.promise, assert.fail, assert.fail, () => true, open());
	const reading = first.refresh();
	first.change('', []);
	first.close(true);
	const second = draftSync(async () => row('server'), assert.fail, assert.fail, () => true, open());
	second.change('', []);
	second.change('B', []);
	gate.reject(status);
	await reading;
	assert.equal(open().local, 'B');
	assert.equal(open().saved, 'A');
	second.close(false);
});

test('navigation before initial 403 preserves pending text without a PUT', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	const gate = Promise.withResolvers();
	const sync = draftSync((body) => {
		assert.equal(body, undefined);
		return gate.promise;
	}, assert.fail, assert.fail, () => true, open());
	const read = sync.refresh();
	sync.change('typed before leaving', []);
	sync.close(true);
	gate.reject(403);
	await read;
	assert.equal(open().local, 'typed before leaving');
});

test('fresh mount offers both a newer OFF draft and earlier recovery text', () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	open().save('earlier');
	store.setItem(open().inputKey, JSON.stringify({ prompt: 'newer OFF' }));
	const {local, saved} = open();
	assert.deepEqual(new Set([local, saved]), new Set(['earlier', 'newer OFF']));
});

test('two existing recovery texts cannot mask a third OFF edit', async () => {
	const store = memoryStorage();
	const open = () => draftStorage('a', 'chat-input', store);
	open().savePair('A', 'B');
	store.setItem(open().inputKey, JSON.stringify({ prompt: 'C' }));
	const reviews = [], writes = [];
	const sync = draftSync(async (body) => {
		if (!body) return row('remote');
		writes.push(body);
		return row(body.prompt, 4);
	}, noop, assert.fail, () => true, { ...open(), review: (...args) => reviews.push(args) });
	await sync.refresh();
	assert.deepEqual(reviews[0], [row('remote'), 'A', 'B', 'C']);
	await sync.resolve('off');
	assert.deepEqual(writes, [row('C')]);
});

test('account switch fences pending reads and stale recovery actions', async () => {
	for (const duringRead of [false, true]) {
		let active = true;
		const reviews = [];
		const sync = draftSync(async (body) => {
			assert.equal(body, undefined);
			return row('private');
		}, assert.fail, assert.fail, () => active, {
			local: 'mine', review: (d) => reviews.push(d), save: assert.fail, discard: assert.fail
		});
		const reading = sync.refresh();
		if (duringRead) active = false;
		await reading;
		active = false;
		await sync.resolve('server');
		await sync.resolve('local');
		assert.equal(reviews.length, duringRead ? 0 : 1);
	}
});

for (const method of ['GET', 'PUT']) {
	test(`expiry during ${method} keeps last typing even when auth tears down before fetch returns`, async () => {
		let active = true;
		const gate = Promise.withResolvers();
		const saved = [];
		const sync = draftSync(() => gate.promise, assert.fail, assert.fail, () => active, {
			save: (text) => saved.push(text)
		});
		if (method === 'PUT') sync.change('first', []);
		const waiting = method === 'GET' ? sync.refresh() : sync.flush();
		sync.change('latest', [{ type: 'image', url: 'private' }]);
		active = false;
		sync.close(false);
		gate.reject(401);
		await waiting;
		sync.change('another account', []);
		assert.equal(saved.at(-1), 'latest');
	});
}

for (const prompt of ['server winner', '']) {
	test(`reenable with ${prompt || 'empty server'} holds live input until explicit choice`, async () => {
		const writes = [], applied = [], reviews = [];
		const sync = draftSync(async (body) => {
			if (!body) return row(prompt);
			writes.push(body);
			return row(body.prompt, 4);
		}, (d) => applied.push(d.prompt), assert.fail, () => true, {
			local: 'local only', review: (d) => reviews.push(d), save: noop, discard: noop
		});
		const reading = sync.refresh();
		sync.change('local only', []);
		await reading;
		await sync.flush();
		await sync.changed(4);
		assert.deepEqual(writes, []);
		assert.deepEqual(applied, []);
		assert.equal(reviews.at(-1).prompt, prompt);
		await sync.resolve('local');
		assert.deepEqual(writes, [row('local only')]);
	});
}

test.each(['A', ''])('typing from %j during an identical recovery GET requires a choice', async (initial) => {
	const gate = Promise.withResolvers();
	const writes = [], applied = [], reviews = [];
	let discarded = false;
	const sync = draftSync(async (body) => {
		if (!body) return gate.promise;
		writes.push(body);
		return row(body.prompt, 4);
	}, (d) => applied.push(d.prompt), assert.fail, () => true, {
		local: 'A', save: noop, discard: () => discarded = true,
		review: (remote, local) => reviews.push([remote, local])
	});
	const reading = sync.refresh();
	sync.change(initial, []);
	sync.change('AB', []);
	const flushing = sync.flush();
	gate.resolve(row('A'));
	await Promise.all([reading, flushing]);
	assert.deepEqual(applied, []);
	assert.equal(discarded, false);
	assert.deepEqual(reviews.at(-1), [row('A'), 'AB']);
	sync.change('ABC', []);
	await sync.flush();
	assert.deepEqual(reviews.at(-1), [row('A'), 'ABC']);
	assert.deepEqual(writes, []);
	await sync.resolve('local');
	assert.deepEqual(writes, [row('ABC')]);
	assert.deepEqual(applied, ['ABC']);
});

test('empty mount does not erase recovery, and independent typing keeps all three choices', async () => {
	const reviews = [], writes = [];
	const sync = draftSync(async (body) => {
		if (body) writes.push(body);
		return row('server');
	}, noop, assert.fail, () => true, {
		local: 'saved', save: assert.fail, discard: noop,
		review: (...args) => reviews.push(args)
	});
	const reading = sync.refresh();
	sync.change('', []);
	await reading;
	assert.deepEqual(reviews.at(-1), [row('server'), 'saved', undefined]);
	sync.change('new', []);
	assert.deepEqual(reviews.at(-1), [row('server'), 'new', 'saved']);
	await sync.flush();
	assert.deepEqual(writes, []);
	await sync.resolve('saved');
	assert.deepEqual(writes, [row('saved')]);
});

test.each(['local', 'saved', 'server'])('403 keeps both owner texts until explicit %s choice', async (choice) => {
	const store = memoryStorage();
	const open = (owner = 'a', key = 'chat-input') => draftStorage(owner, key, store);
	open().save('A');
	let active = true;
	const gate = Promise.withResolvers();
	const writes = [], applied = [], reviews = [];
	const first = draftSync((body) => {
		if (body) writes.push(body);
		return gate.promise;
	}, assert.fail, noop, () => active, open());
	const reading = first.refresh();
	first.change('', []);
	first.change('B', []);
	gate.reject(403);
	await reading;
	active = false;
	first.close(false, true);
	first.change('other owner', []);
	await first.flush();
	for (const other of [open('b'), open('a', 'chat-input-other')]) {
		assert.equal(other.local, undefined);
		assert.equal(other.saved, undefined);
	}

	// Even when B already matches the server, A must still be offered.
	const remote = row(choice === 'saved' ? 'B' : 'server');
	const next = draftSync(async (body) => {
		if (!body) return remote;
		writes.push(body);
		return row(body.prompt, 4);
	}, (d) => applied.push(d.prompt), assert.fail, () => true, {
		...open(), review: (...args) => reviews.push(args)
	});
	const reopening = next.refresh();
	next.change('', []);
	await reopening;
	await next.flush();
	assert.deepEqual(writes, []);
	assert.deepEqual(applied, []);
	assert.deepEqual(reviews, [[remote, 'B', 'A']]);
	assert.equal(first.recoveryText(), 'B');
	await next.resolve(choice);
	const selected = { local: 'B', saved: 'A', server: 'server' }[choice];
	assert.deepEqual(applied, [selected]);
	assert.deepEqual(writes, choice === 'server' ? [] : [row(selected)]);
	assert.equal(open().local, undefined);
	assert.equal(open().saved, undefined);
});

test('choosing server after reload never writes the browser copy', async () => {
	const applied = [], writes = [];
	let discarded = false;
	const sync = draftSync(async (body) => {
		if (body) writes.push(body);
		return row('server');
	}, (d) => applied.push(d.prompt), assert.fail, () => true, {
		local: 'browser', save: noop, review: noop, discard: () => discarded = true
	});
	await sync.refresh();
	assert.deepEqual(applied, []);
	await sync.resolve('server');
	await sync.flush();
	assert.deepEqual(applied, ['server']);
	assert.equal(discarded, true);
	assert.deepEqual(writes, []);
});
