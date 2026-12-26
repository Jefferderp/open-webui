import assert from 'node:assert/strict';
import { test } from 'vitest';
import { draftSync, draftKey } from '../../src/lib/components/chat/drafts.ts';

test('only enabled, personal and fully loaded surfaces can start synchronization', () => {
	const home = { enabled: true, owner: 'a', href: '/', id: '' };
	const saved = { ...home, id: 'saved', chat: { id: 'saved', user_id: 'a' } };
	assert.equal(draftKey(home), 'new');
	assert.equal(draftKey(saved), 'saved');
	for (const flags of [
		{ enabled: false },
		{ loading: true },
		{ temporary: true },
		{ embedded: true },
		{ owner: '' }
	]) {
		assert.equal(draftKey({ ...home, ...flags }), null);
		assert.equal(draftKey({ ...saved, ...flags }), null);
	}
	assert.equal(draftKey({ ...home, href: '/folders/id' }), null);
	assert.equal(draftKey({ ...saved, owner: 'b' }), null);
	assert.equal(draftKey({ ...saved, id: 'another' }), null);
});

test('a stale tab never rebases a pending edit or clear over the winning write', async () => {
	const { tab, request, writes } = server();
	const a = tab(),
		b = tab();
	a.change('winner', []);
	b.change('stale', []);
	await a.flush();
	await b.refresh();
	await b.clear();
	await b.flush();
	assert.deepEqual(b.errors, [409]);
	assert.equal(writes.length, 2);
	assert.equal((await request()).prompt, 'winner');
});

function server() {
	let row = { version: 0, prompt: '', files: [] };
	const writes = [];
	const request = async (body) => {
		if (!body) return row;
		writes.push(body);
		if (body.version !== row.version) throw 409;
		row = { ...body, version: row.version + 1 };
		return row;
	};
	const tab = (send = request) => {
		const applied = [];
		const errors = [];
		return {
			applied,
			errors,
			...draftSync(
				send,
				(draft) => applied.push(draft),
				(err) => errors.push(err)
			)
		};
	};
	return { tab, request, writes };
}

test('restore and clear propagate, but only uploaded references leave the composer', async () => {
	const { tab, writes } = server();
	const a = tab(),
		b = tab();
	await a.refresh();
	await b.refresh();
	a.change('text', [
		{ type: 'file', id: 'doc', status: 'uploaded', context: 'full', file: { secret: 1 } },
		{ type: 'file', id: 'tmp', status: 'uploading' },
		{ type: 'image', url: 'data:xyz' },
		{ type: 'filesystem', id: '/private' }
	]);
	await a.flush();
	assert.deepEqual(writes, [
		{ version: 0, prompt: 'text', files: [{ id: 'doc', context: 'full' }] }
	]);
	await b.refresh();
	assert.equal(b.applied.at(-1).prompt, 'text');
	await a.clear();
	await b.refresh();
	assert.equal(b.applied.at(-1).prompt, '');
	assert.deepEqual(b.applied.at(-1).files, []);
});

test('send drains the in-flight save, without letting an older timer resurrect it', async () => {
	const { tab, request, writes } = server();
	const gate = Promise.withResolvers();
	const a = tab(async (body) => {
		await gate.promise;
		return request(body);
	});
	a.change('first', []);
	const writing = a.flush();
	a.change('second', []);
	a.clear();
	a.close(true);
	gate.resolve();
	await writing;
	assert.deepEqual(
		writes.map((r) => [r.version, r.prompt]),
		[
			[0, 'first'],
			[1, '']
		]
	);
});

test('typing before the initial read can save over an empty revision, never a later edit', async () => {
	for (const competing of [false, true]) {
		const { tab, request, writes } = server();
		await request({ version: 0, prompt: '', files: [] });
		const gate = Promise.withResolvers();
		const a = tab(async (body) => {
			const response = await request(body);
			if (!body) await gate.promise;
			return response;
		});
		const reading = a.refresh();
		a.change('typing', []);
		const saving = a.flush();
		if (competing) await request({ version: 1, prompt: 'winner', files: [] });
		gate.resolve();
		await Promise.all([reading, saving]);
		assert.deepEqual(a.applied, []);
		assert.deepEqual(a.errors, competing ? [409] : []);
		assert.equal(writes.at(-1).version, 1);
		assert.equal((await request()).prompt, competing ? 'winner' : 'typing');
	}
});

test('early typing never adopts an unseen nonempty draft as its base', async () => {
	const { tab, request } = server();
	await request({ version: 0, prompt: 'unseen', files: [] });
	const a = tab();
	const reading = a.refresh();
	a.change('typing', []);
	await reading;
	await a.flush();
	assert.deepEqual(a.applied, []);
	assert.deepEqual(a.errors, [409]);
	assert.equal((await request()).prompt, 'unseen');
});

test('late restore cannot clobber typing, pending uploads or a new route', async () => {
	const { tab, request } = server();
	await request({ version: 0, prompt: 'earlier', files: [] });
	for (const change of [
		(a) => a.change('now', []),
		(a) => a.change('', [{ status: 'uploading' }]),
		(a) => a.close(true)
	]) {
		const a = tab();
		const reading = a.refresh();
		change(a);
		await reading;
		assert.deepEqual(a.applied, []);
		a.close(false);
	}
});

test('disable cancels debounce and queued work; navigation flushes the old key', async () => {
	const { tab, writes } = server();
	const a = tab();
	a.change('local', []);
	a.close(false);
	await a.flush();
	assert.equal(writes.length, 0);
	const b = tab();
	b.change('saved', []);
	b.close(true);
	assert.equal(writes[0].prompt, 'saved');
});

test('a rejected older snapshot cannot swallow the send clear or final edit on navigation', async () => {
	for (const next of ['', 'corrected']) {
		const { tab, request } = server();
		await request({ version: 0, prompt: 'saved earlier', files: [] });
		const gate = Promise.withResolvers();
		const a = tab((body) => (body?.prompt === 'invalid' ? gate.promise : request(body)));
		await a.refresh();
		a.change('invalid', []);
		const writing = a.flush();
		if (next) a.change(next, []);
		else a.clear();
		a.close(true);
		gate.reject(422);
		await writing;
		assert.equal((await request()).prompt, next);
	}
});

test('removing a local upload catches up with a remote clear or delayed restore', async () => {
	for (const clear of [true, false]) {
		const { tab, request, writes } = server();
		await request({ version: 0, prompt: 'draft', files: [] });
		const a = tab();
		const reading = a.refresh();
		if (clear) await reading;
		const text = clear ? 'draft' : '';
		a.change(text, [{ status: 'uploading' }]);
		await reading;
		if (clear) {
			await request({ version: 1, prompt: '', files: [] });
			await a.changed(2);
		}
		assert.equal(a.applied.at(-1)?.prompt ?? '', text);
		await a.change(text, []);
		assert.equal(a.applied.at(-1)?.prompt, clear ? '' : 'draft');
		assert.equal(writes.length, clear ? 2 : 1);
	}
});

test('a refresh drops deleted uploads even if the stored draft version did not change', async () => {
	const { tab } = server();
	let files = [{ id: 'doc', type: 'file', status: 'uploaded', name: 'doc.txt' }];
	const a = tab(async () => ({ version: 1, prompt: 'keep text', files }));
	await a.refresh();
	assert.equal(a.applied[0].files[0].name, 'doc.txt');
	files = [];
	await a.refresh();
	assert.deepEqual(a.applied.at(-1).files, []);
	assert.equal(a.applied.at(-1).prompt, 'keep text');
	await a.refresh();
	assert.equal(a.applied.length, 2);
});

test('conflict recovery follows typing only in the original composer', async () => {
	let writes = 0;
	const sync = draftSync(async () => { writes++; throw 409; }, () => {}, () => {});
	sync.change('first', []);
	await sync.flush();
	sync.change('first and second', []);
	assert.equal(sync.recoveryText(), 'first and second');
	sync.close(true);
	sync.change('another conversation', []);
	assert.equal(sync.recoveryText(), 'first and second');
	await sync.flush();
	assert.equal(writes, 1);
});

test('a navigation conflict offers the latest unsaved text without overwriting the winner', async () => {
	const { request } = server();
	const gate = Promise.withResolvers();
	const warnings = [];
	const a = draftSync(
		async (body) => {
			await gate.promise;
			return request(body);
		},
		() => assert.fail('must not update the next editor'),
		(...args) => warnings.push(args)
	);
	a.change('first', []);
	const writing = a.flush();
	a.change('last edit', []);
	a.close(true);
	await request({ version: 0, prompt: 'winner', files: [] });
	gate.resolve();
	await writing;
	assert.deepEqual(warnings, [[409, 'last edit']]);
	assert.equal((await request()).prompt, 'winner');
});

test('leaving a chat then disabling sync cancels writes waiting behind an older request', async () => {
	const { request, writes } = server();
	const gate = Promise.withResolvers();
	let enabled = true;
	const a = draftSync(
		async (body) => {
			const result = await request(body);
			await gate.promise;
			return result;
		},
		() => assert.fail(),
		() => assert.fail(),
		() => enabled
	);
	a.change('first', []);
	const writing = a.flush();
	a.change('private', []);
	a.close(true);
	enabled = false;
	gate.resolve();
	await writing;
	assert.deepEqual(writes.map((write) => write.prompt), ['first']);
});

test('a forbidden read cancels pending writes, including on navigation', async () => {
	const { tab, writes, request } = server();
	const a = tab(async (body) => {
		if (!body) throw 403;
		return request(body);
	});
	const reading = a.refresh();
	a.change('never upload', []);
	a.close(true);
	await reading;
	await a.flush();
	assert.deepEqual(writes, []);
});

test('a newer event arriving before our save response triggers a new read', async () => {
	const { tab, request } = server();
	const gate = Promise.withResolvers();
	const a = tab(async (body) => {
		const response = await request(body);
		if (body) await gate.promise;
		return response;
	});
	a.change('my text', []);
	const saving = a.flush();
	await request({ version: 1, prompt: 'newer', files: [] });
	await a.changed(2);
	gate.resolve();
	await saving;
	assert.equal(a.applied.at(-1)?.prompt, 'newer');
});
