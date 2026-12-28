import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';

const reply = (prompt) => `Fixture reply for ${prompt}`;
const chatPath = (id) => `/v1/chats/${id}`;
const contents = (rows) => rows.map((row) => row.content);
const queueAction = ({ current, pending }, action) => ({
	action, parent_id: current.id, ids: pending.map((row) => row.id), expected_done: !!current.done,
	expected_revision: current.meta?.queue_revision ?? 0
});

// Use the disposable browser session's cookies. Read the persisted tree rather
// than trusting the optimistic UI, and check the actual provider context too.
export async function safety(p, { base, provider, state, release, until, act, button, see, send, startChat }) {
	async function api(path, data, status = 200, method = data ? 'POST' : 'GET') {
		const response = await p.evaluate(async ({ path, method, data }) => {
			const r = await fetch('/api' + path, {
				method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data)
			});
			return { status: r.status, result: await r.json() };
		}, { path, method, data });
		assert.equal(response.status, status, `${method} ${path}: ${response.status}`);
		return response.result;
	}

	async function tree(path) {
		const { chat, archived, run_ids } = await api(path);
		const { messages, currentId } = chat.history;
		const pending = Object.values(messages).filter((m) => m.meta?.status === 'pending')
			.sort((a, b) => a.meta.queue_position - b.meta.queue_position);
		return { messages, current: messages[currentId], pending, archived, runs: run_ids };
	}

	async function settled(path, prompt) {
		await until(`saved reply for ${prompt}`, async () => {
			const { current, runs } = await tree(path);
			return current?.done && current.content === reply(prompt) && !runs.length;
		});
		return tree(path);
	}

	async function branch(kind) {
		const start = (await state()).runs.length;
		const root = `root-${kind}`, hold = `hold-${kind}`, waiting = `waiting-${kind}`;
		const alternate = `alternate-${kind}`;
		await startChat(p, root);
		const path = chatPath(new URL(p.url()).pathname.split('/').pop());
		const first = await settled(path, root);
		await see(p, reply(root)).waitFor();
		await act(p, '/chat/completions', () => send(p, hold));
		await until(hold, async () => (await state()).runs.at(-1) === hold);
		await act(p, '/chat/completions', () => send(p, waiting));
		await p.locator('form li').filter({ hasText: waiting }).waitFor();
		const held = await tree(path);
		assert.deepEqual(contents(held.pending), [waiting]);
		assert.ok(!held.current.done);
		const resume = button(p, 'Resume queue');
		let stale;
		if (kind !== 'inactive') {
			await act(p, '/queue', () => button(p, 'Pause queue').click());
			await resume.waitFor();
			await release(hold);
			stale = queueAction(await settled(path, hold), 'resume');
			await see(p, reply(hold)).waitFor();
		}

		const regenerate = kind === 'regenerate';
		if (regenerate) {
			await p.locator('button[aria-label="Regenerate"]:visible').last().click();
			await p.locator('button:visible').filter({ hasText: /^\s*Try Again\s*$/ }).click();
		} else {
			const id = first.current.parentId;
			const message = p.locator(`#message-${id}`);
			await message.hover();
			await button(message, 'Edit').click();
			await p.locator(`#message-edit-${id}`).fill(alternate);
			await p.locator('#confirm-edit-message-button').click();
		}
		const sibling = regenerate ? hold : alternate;
		await until(`sibling selected: ${kind}`, async () => {
			const { current } = await tree(path);
			return current.id !== held.current.id && current.done && current.content === reply(sibling);
		});
		await see(p, reply(sibling)).waitFor();
		await resume.waitFor({ state: 'hidden' });
		const other = await tree(path);
		const expected = [root, hold, sibling];
		const context = [root, reply(root), hold];
		assert.deepEqual((await state()).requests.at(-1).context, regenerate ? context : [alternate]);
		if (kind === 'inactive') {
			// Finish the old stream only after another branch is selected.
			await release(hold);
			await until('inactive stream complete', async () => {
				const saved = await tree(path);
				return saved.messages[held.current.id].done && !saved.runs.length;
			});
			await p.reload();
			await see(p, reply(alternate)).waitFor();
		} else {
			// An old Resume must not be treated as a fresh branch selection.
			await api(path + '/queue', stale, 409);
		}
		const saved = await tree(path);
		assert.equal(saved.current.id, other.current.id);
		assert.deepEqual(contents(saved.pending), [waiting]);
		assert.equal(saved.pending[0].parentId, held.current.id);
		assert.deepEqual((await state()).runs.slice(start), expected);
		if (kind !== 'inactive') {
			await button(p, 'Previous message').click();
			await resume.waitFor();
			const back = await tree(path);
			assert.equal(back.current.id, held.current.id);
			assert.equal(back.current.meta.queue_paused, true);
			const queued = [waiting];
			if (!regenerate) {
				queued.push('follow-on');
				await act(p, '/chat/completions', () => send(p, 'follow-on'));
			}
			assert.deepEqual(contents((await tree(path)).pending), queued);
			assert.deepEqual((await state()).runs.slice(start), expected);
			await act(p, '/queue', () => resume.click());
			const drained = await settled(path, queued.at(-1));
			assert.deepEqual(drained.pending, []);
			await p.reload();
			await see(p, reply(queued.at(-1))).waitFor();
			const log = await state();
			assert.deepEqual(log.runs.slice(start), [...expected, ...queued]);
			context.push(reply(hold));
			for (const [i, prompt] of queued.entries()) {
				assert.deepEqual(log.requests[start + expected.length + i].context, [...context, prompt]);
				context.push(prompt, reply(prompt));
			}
		}
		console.log('Branch safety passed:', kind);
	}

	const A = 'queue-fixture', B = 'queue-alternate';
	const settings = [
		{ temperature: 0.13, top_p: 0.41, seed: 101, max_tokens: 81 },
		{ temperature: 0.87, top_p: 0.93, seed: 202, max_tokens: 162 },
		{ temperature: 0.55, top_p: 0.62, seed: 303, max_tokens: 243 }
	];
	const sessions = [randomUUID(), randomUUID()];
	async function submit(content, index, chat, model = index === 1 ? B : A, status = 200) {
		const parent_id = chat?.parent ?? null;
		return api('/chat/completions', {
			id: randomUUID(), session_id: sessions[index % 2], stream: true, background_tasks: {},
			model, params: settings[index], parent_id,
			user_message: {
				id: randomUUID(), parentId: parent_id, childrenIds: [], role: 'user',
				content, models: [model], timestamp: Math.floor(Date.now() / 1000)
			},
			...(chat && { chat_id: chat.id, queue: true })
		}, status);
	}

	async function heldChat(kind) {
		const start = (await state()).runs.length;
		const hold = `hold-${kind}`, next = `next-${kind}`;
		const { chat_id: id } = await submit(hold, 0);
		const path = chatPath(id);
		await until(hold, async () => (await state()).runs.at(-1) === hold);
		const { current } = await tree(path);
		assert.ok(!current.done);
		const chat = { id, parent: current.id };
		assert.equal((await submit(next, 1, chat)).queued, true);
		assert.deepEqual(contents((await tree(path)).pending), [next]);
		return { start, hold, next, path, chat };
	}

	async function operation(kind) {
		const { start, hold, next, path } = await heldChat(kind);
		let clone;
		if (kind === 'archive') assert.equal((await api(path + '/archive', {})).archived, true);
		if (kind === 'delete') assert.equal(await api(path, undefined, 200, 'DELETE'), true);
		if (kind === 'clone') {
			clone = chatPath((await api(path + '/clone', { title: 'Fixture copy' })).id);
			assert.notEqual(clone, path);
		}
		await release(hold);
		await until(`${kind} stream closed`, async () => (await state()).closed.includes(hold));
		if (kind === 'delete') {
			// The chat API returns not-found as 401, even to the former owner.
			await api(path, undefined, 401);
		} else if (kind === 'archive') {
			await until('archived run stopped', async () => !(await tree(path)).runs.length);
			const archived = await tree(path);
			assert.equal(archived.archived, true);
			assert.equal(archived.current.meta.queue_paused, true);
			assert.deepEqual(contents(archived.pending), [next]);
			await api(path + '/queue', queueAction(archived, 'resume'), 409);
			assert.equal((await api(path + '/archive', {})).archived, false);
			const restored = await tree(path);
			assert.equal(restored.current.meta.queue_paused, true);
			assert.deepEqual(contents(restored.pending), [next]);
		} else {
			assert.deepEqual((await settled(path, next)).pending, []);
			const copy = await tree(clone);
			assert.deepEqual(copy.runs, []);
			assert.deepEqual(copy.pending, []);
			assert.equal(Object.keys(copy.messages).length, 2);
			assert.equal(copy.messages[copy.current.parentId].content, hold);
			assert.equal(copy.current.role, 'assistant');
			assert.equal(copy.current.done, true);
			assert.ok(!copy.current.meta?.run_id && !copy.current.meta?.queue_paused);
			assert.deepEqual(copy.current.childrenIds, []);
		}
		assert.deepEqual((await state()).runs.slice(start), clone ? [hold, next] : [hold]);
		if (clone) {
			const { current } = await tree(clone);
			const prompt = 'inspect-copy';
			await submit(prompt, 0, { id: clone.split('/').pop(), parent: current.id });
			await settled(clone, prompt);
			assert.deepEqual((await state()).requests.at(-1).context, [prompt]);
		}
		console.log('Queue lifecycle passed:', kind);
	}

	async function routing(kind) {
		const { start, hold, next, path, chat } = await heldChat(kind);
		const last = `last-${kind}`;
		const change = async (action) => api(path + '/queue', queueAction(await tree(path), action));
		if (kind === 'resume') {
			assert.equal((await change('pause')).paused, true);
			const delayed = queueAction(await tree(path), 'resume');
			assert.equal((await change('resume')).paused, false);
			assert.equal((await change('pause')).paused, true);
			await api(path + '/queue', delayed, 409);
			assert.equal((await tree(path)).current.meta.queue_paused, true);
		}
		if (kind === 'auto') {
			assert.equal((await submit('invalid', 1, chat, 'not-listed', 400)).detail, 'Model not found');
		}
		assert.equal((await submit(last, 2, chat)).queued, true);
		// Change the chat defaults after submission. Neither turn may inherit them.
		const defaults = { models: [B], params: { ...settings[0], seed: 404 } };
		await api(path, { chat: defaults });
		const saved = (await api(path)).chat;
		assert.deepEqual(saved.models, defaults.models);
		assert.deepEqual(saved.params, defaults.params);
		assert.deepEqual(contents((await tree(path)).pending), [next, last]);
		if (kind === 'missing') {
			assert.ok((await fetch(provider + '/hide-alternate', { method: 'POST' })).ok);
			assert.deepEqual((await api('/models?refresh=true')).data.map((m) => m.id), [A]);
		}
		assert.deepEqual((await state()).runs.slice(start), [hold]);
		await release(hold);
		if (kind === 'resume') {
			const idle = await settled(path, hold);
			assert.equal(idle.current.meta.queue_paused, true);
			assert.deepEqual(contents(idle.pending), [next, last]);
			assert.deepEqual((await state()).runs.slice(start), [hold]);
			assert.equal((await change('resume')).paused, false);
		}
		if (kind === 'missing') {
			await until('unavailable model failure', async () => (await tree(path)).current.error);
			const { current, messages, pending } = await tree(path);
			assert.ok(current.done && current.meta.queue_paused);
			assert.equal(messages[current.parentId].content, next);
			assert.deepEqual(contents(pending), [last]);
			assert.equal(pending[0].parentId, current.id);
			assert.deepEqual((await state()).runs.slice(start), [hold]);
		} else {
			const done = await settled(path, last);
			assert.deepEqual(done.pending, []);
			assert.equal(Object.keys(done.messages).length, 6);
			const log = await state();
			assert.deepEqual(log.runs.slice(start), [hold, next, last]);
			assert.deepEqual(log.requests.slice(start), [
				{ model: A, params: settings[0], context: [hold] },
				{ model: B, params: settings[1], context: [hold, reply(hold), next] },
				{ model: A, params: settings[2], context: [hold, reply(hold), next, reply(next), last] }
			]);
		}
		console.log('Model routing passed:', kind);
	}

	for (const kind of ['edit', 'regenerate', 'inactive']) await branch(kind);
	for (const kind of ['archive', 'delete', 'clone']) await operation(kind);
	for (const kind of ['auto', 'resume', 'missing']) await routing(kind);
	// Catch late callbacks even if they ran between scenarios.
	const forbidden = ['waiting-inactive', 'next-archive', 'next-delete', 'invalid', 'next-missing', 'last-missing'];
	for (const { context } of (await state()).requests) {
		for (const prompt of forbidden) assert.ok(!context.includes(prompt), `Leaked: ${prompt}`);
	}
}
