import { readFileSync } from 'node:fs';
import { transformSync } from 'esbuild';
import { expect, it, vi } from 'vitest';

// Exercise the actual navigation handlers and pending-child traversal without mounting Chat.
const component = readFileSync('src/lib/components/chat/Messages.svelte', 'utf8');
const utils = readFileSync('src/lib/utils/index.ts', 'utf8');
const traversal = utils.slice(utils.indexOf('const getDeepestChildId ='), utils.indexOf('const toTokenCount ='));
const handlers = component.slice(component.indexOf('const gotoMessage ='), component.indexOf('const rateMessage ='));
const { code } = transformSync(traversal + handlers, { loader: 'ts' });
const create = Function('env', `with (env) { ${code} return { gotoMessage, showPreviousMessage, showNextMessage }; }`);

function fixture() {
	const messages = {};
	for (const id of ['A', 'B', 'C', 'D']) {
		messages[id] = { id, parentId: 'root', childrenIds: [], role: 'assistant', done: true };
	}
	messages.root = { id: 'root', parentId: null, childrenIds: Object.keys(messages) };
	messages.A.meta = messages.D.meta = { queue_paused: true };
	messages.A.childrenIds = ['queued'];
	messages.queued = { id: 'queued', parentId: 'A', role: 'user', meta: { status: 'pending' } };
	const env = {
		chatId: 'chat', history: { currentId: 'C', messages }, server: 'C', requests: [],
		$settings: { scrollOnBranchChange: false, fork: { enhancedQueue: true } },
		document: {}, tick: async () => {}, toast: { warning: vi.fn() },
		WEBUI_API_BASE_URL: '/api', getAccessToken: () => 'token',
		fetch: async (url, options) => {
			const body = JSON.parse(options.body);
			env.requests.push({ url, method: options.method, ...body });
			if (body.previous_id !== env.server && body.parent_id !== env.server) return { ok: false, status: 409 };
			env.server = body.parent_id;
			return { ok: true };
		}
	};
	return Object.assign(env, create(env), { messages });
}

it('C → ordinary B → paused A selects from C; browsing back through B and C keeps A confirmed', async () => {
	const f = fixture();
	await f.showPreviousMessage(f.messages.C);
	expect(f.history.currentId).toBe('B');
	expect(f.requests).toEqual([]);
	await f.showPreviousMessage(f.messages.B);
	expect(f.requests).toEqual([{
		url: '/api/chats/chat/queue', method: 'POST', action: 'select', parent_id: 'A', previous_id: 'C', ids: []
	}]);
	expect(f.history.currentId).toBe('A');
	await f.showNextMessage(f.messages.A);
	await f.showNextMessage(f.messages.B);
	expect(f.requests).toHaveLength(1);
	await f.showNextMessage(f.messages.C);
	expect(f.requests[1]).toMatchObject({ action: 'select', previous_id: 'A', parent_id: 'D' });
	expect(f.history.currentId).toBe('D');
});

it('indexed navigation rejects a stale selection without retrying or advancing either cursor', async () => {
	const f = fixture();
	await f.gotoMessage(f.messages.C, 1);
	expect(f.requests).toEqual([]);
	f.server = 'D';
	await f.gotoMessage(f.messages.B, 0);
	expect(f.requests).toHaveLength(1);
	expect(f.toast.warning).toHaveBeenCalledOnce();
	expect(f.history.currentId).toBe('B');
	expect(f.server).toBe('D');
	f.server = 'C';
	await f.gotoMessage(f.messages.B, 0);
	expect(f.requests.map((r) => r.previous_id)).toEqual(['C', 'C']);
	expect(f.history.currentId).toBe('A');
});

it('a delayed success cannot move a newer view, but still confirms the server branch', async () => {
	const f = fixture();
	const gate = Promise.withResolvers();
	const fetch = f.fetch;
	f.fetch = async (...args) => { await gate.promise; return fetch(...args); };
	const pending = f.gotoMessage(f.messages.C, 0);
	await f.showPreviousMessage(f.messages.C);
	gate.resolve();
	await pending;
	expect(f.history.currentId).toBe('B');
	await f.gotoMessage(f.messages.B, 3);
	expect(f.requests.at(-1)).toMatchObject({ previous_id: 'A', parent_id: 'D' });
	expect(f.history.currentId).toBe('D');
});

it.each(['chat', 'history', 'turn'])('resets the server baseline on a new %s', async (change) => {
	const f = fixture();
	await f.showPreviousMessage(f.messages.C);
	if (change === 'chat') f.chatId = 'other';
	if (change === 'history') f.history = structuredClone(f.history);
	if (change === 'turn') f.history.currentId = 'D';
	f.server = f.history.currentId;
	await f.gotoMessage(f.messages[f.history.currentId], 0);
	expect(f.requests[0]).toMatchObject({ previous_id: change === 'turn' ? 'D' : 'B', parent_id: 'A' });
	expect(f.history.currentId).toBe('A');
});

it('disabled enhancement keeps legacy traversal local', async () => {
	const f = fixture();
	f.$settings.fork.enhancedQueue = false;
	await f.gotoMessage(f.messages.C, 0);
	expect(f.history.currentId).toBe('queued');
	expect(f.requests).toEqual([]);
});
