import assert from 'node:assert/strict';
import { setTimeout as delay } from 'node:timers/promises';
import { chromium, firefox } from 'playwright-core';
import { safety } from './safety.mjs';

const [, , base, provider] = process.argv;
const browsers = new Set();
const errors = [];
const button = (p, name) => p.getByRole('button', { name, exact: true }).first();
const see = (p, text) => p.getByText(text, { exact: true }).first();
const input = (p) => p.locator('#chat-input').first();
const draft = async (p) => (await input(p).innerText()).trim();
const stop = (p) => button(p, 'Stop');
const state = async () => (await fetch(provider + '/runs')).json();
const release = async (id) => assert.ok((await fetch(`${provider}/release/${id}`, { method: 'POST' })).ok);

async function until(description, condition) {
	const end = Date.now() + 30000;
	while (Date.now() < end) {
		if (await condition()) return;
		await delay(150);
	}
	throw Error('Timed out waiting for ' + description);
}

async function open(engine, url = base, options = {}) {
	const browser = await engine.launch();
	browsers.add(browser);
	console.log(engine.name(), browser.version(), url);
	const p = await browser.newPage({ viewport: { width: 1400, height: 880 }, serviceWorkers: 'block', ...options });
	p.setDefaultTimeout(35000);
	const welcome = p.getByRole('dialog').getByRole('button', { name: /Okay, Let.s Go!/ });
	await p.addLocatorHandler(welcome, () => welcome.click());
	p.on('pageerror', (e) => errors.push(e.message));
	p.on('response', (r) => {
		if (r.status() >= 500) errors.push(`${r.status()} ${new URL(r.url()).pathname}`);
	});
	await p.route('**/*', (r) => new URL(r.request().url()).origin === base ? r.continue() : r.abort());
	await p.goto(url, { waitUntil: 'domcontentloaded' });
	await input(p).waitFor();
	return p;
}

async function closeAll() {
	for (const browser of browsers) {
		await browser.close();
		assert.equal(browser.isConnected(), false);
	}
	browsers.clear();
}

async function write(p, text) {
	await input(p).click();
	await p.keyboard.press('Control+a');
	await p.keyboard.insertText(text);
	await until('composer: ' + text, async () => (await draft(p)) === text);
}

async function send(p, text) {
	await write(p, text);
	await p.keyboard.press('Enter');
}

async function act(p, suffix, action) {
	const [response] = await Promise.all([
		p.waitForResponse((r) => r.request().method() === 'POST' && new URL(r.url()).pathname.endsWith(suffix)),
		action()
	]);
	assert.ok(response.ok(), `${suffix}: ${response.status()}`);
}

async function cancelAndResume(p) {
	const start = (await state()).runs.length;
	await act(p, '/chat/completions', () => send(p, 'hold-cancel'));
	await until('blocked request', async () => (await state()).runs.at(-1) === 'hold-cancel');
	await act(p, '/chat/completions', () => send(p, 'inspect-only'));
	const queued = p.locator('form li').filter({ hasText: 'inspect-only' });
	await queued.getByText('queue-fixture', { exact: true }).waitFor();
	await act(p, '/cancel', () => stop(p).click());
	await button(p, 'Resume queue').waitFor();
	await p.getByText(/Remote tools may still be running/).first().waitFor();
	await release('hold-cancel');
	await p.reload();
	await button(p, 'Resume queue').waitFor();
	await queued.getByText('queue-fixture', { exact: true }).waitFor();
	assert.deepEqual((await state()).runs.slice(start), ['hold-cancel']);
	await act(p, '/queue', () => button(p, 'Resume queue').click());
	await see(p, 'Fixture reply for inspect-only').waitFor();
	const report = await state();
	assert.deepEqual(report.runs.slice(start), ['hold-cancel', 'inspect-only']);
	assert.deepEqual(report.requests.at(-1).context, ['inspect-only']);
	console.log('Stop held the queue; resume excluded the cancelled turn from model input.');
}

async function turnArrows(p) {
	// Give the three fixture answers enough height to require scrolling.
	const style = await p.addStyleTag({ content: '#messages-container .message-listitem { min-height: 55vh }' });
	const pane = p.locator('#messages-container');
	await pane.evaluate((el) => (el.scrollTop = 0));
	for (const [index, direction] of [[1, 'Next'], [3, 'Next'], [5, 'Next'], [3, 'Previous'], [1, 'Previous']]) {
		const row = pane.locator('.message-listitem').nth(index);
		await button(p, `${direction} assistant message`).click();
		await until(`reply at row ${index} aligned below header`, () => row.evaluate((el) => {
			const pane = el.closest('#messages-container');
			const offset = el.getBoundingClientRect().top - pane.getBoundingClientRect().top;
			return offset >= 0 && offset < 100;
		}));
		const up = button(p, 'Previous assistant message');
		const down = button(p, 'Next assistant message');
		await until('both arrows visible with correct availability', async () =>
			(await up.isVisible()) && (await down.isVisible()) &&
			(await up.isDisabled()) === (index === 1) && (await down.isDisabled()) === (index === 5)
		);
		const [a, b] = await Promise.all([up.boundingBox(), down.boundingBox()]);
		assert.ok(a.x + a.width < b.x && Math.abs(a.y - b.y) < 1, 'arrows side by side');
	}
	await style.evaluate((el) => el.remove());
}

async function reopenedHistory(p) {
	// A cold load must allow navigation past the initial eight mounted messages.
	const id = await p.evaluate(async () => {
		const messages = {};
		let currentId = null;
		for (let n = 1; n <= 10; n++) {
			for (const role of ['user', 'assistant']) {
				const id = crypto.randomUUID();
				if (currentId) messages[currentId].childrenIds.push(id);
				messages[id] = {
					id, role, parentId: currentId, childrenIds: [], done: true,
					content: `${role} number ${n}.`, model: 'queue-fixture', models: ['queue-fixture']
				};
				currentId = id;
			}
		}
		const chat = { title: 'Long history', models: ['queue-fixture'], history: { messages, currentId } };
		const res = await fetch('/api/v1/chats/import', {
			method: 'POST', headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ chats: [{ chat, current_message_id: currentId }] })
		});
		if (!res.ok) throw Error(`History fixture: ${res.status}`);
		return (await res.json())[0].id;
	});
	await p.goto(`${base}/c/${id}`);
	const up = button(p, 'Previous assistant message');
	await up.waitFor();
	await p.addStyleTag({ content: '#messages-container .message-listitem { min-height: 55vh }' });
	const pane = p.locator('#messages-container');
	await pane.evaluate((el) => (el.scrollTop = el.scrollHeight));
	await until('previous turn enabled', () => up.isEnabled());
	for (let n = 0; n < 10 && (await up.isEnabled()); n++) {
		await up.click();
		await p.evaluate(async () => {
			// Include the two frames used to correct virtual row heights.
			for (let frame = 0; frame < 3; frame++) await new Promise(requestAnimationFrame);
		});
	}
	assert.ok(await up.isDisabled());
	assert.equal(await pane.locator('.assistant-turn').count(), 10, 'older replies reachable after cold load');
}

async function queue() {
	const a = await open(chromium);
	await send(a, 'hold-first');
	await a.waitForURL('**/c/*');
	await stop(a).waitFor();
	await see(a, 'First example').waitFor();
	const url = a.url();
	const b = await open(firefox, url);
	await stop(b).waitFor();
	await write(a, 'unsent draft');
	await until('cross-engine draft', async () => (await draft(b)) === 'unsent draft');
	await send(a, 'second');
	await see(b, 'second').waitFor();
	await until('draft cleared on send', async () => (await draft(b)) === '');
	await send(b, 'third');
	await see(a, 'third').waitFor();
	await button(a, 'Pause queue').click();
	await button(b, 'Resume queue').waitFor();
	await b.reload();
	await button(b, 'Resume queue').waitFor();
	const item = a.locator('form li').filter({ hasText: 'second' });
	await button(item, 'Edit').click();
	await item.locator('textarea').fill('corrected second');
	await button(item, 'Save').click();
	await see(b, 'corrected second').waitFor();
	await button(b, 'Resume queue').click();
	await button(a, 'Pause queue').waitFor();
	await closeAll();
	const before = await state();
	assert.deepEqual(before.runs, ['hold-first']);
	assert.deepEqual(before.titles, ['First example']);
	assert.deepEqual(before.finished, []);
	console.log('Draft sync, edit and persisted pause/resume passed. Both browsers closed.');
	await release('hold-first');
	await until('unattended drain and refinement', async () => {
		const log = await state();
		return log.finished.length >= 3 && log.titles.length >= 2;
	});
	const log = await state();
	assert.deepEqual(log.runs, ['hold-first', 'corrected second', 'third']);
	assert.deepEqual(log.finished, log.runs);
	assert.deepEqual(log.titles, ['First example', 'Refined example']);
	const p = await open(chromium, url);
	for (const prompt of log.runs) await see(p, `Fixture reply for ${prompt}`).waitFor();
	await see(p, 'Refined example').waitFor();
	assert.equal(await draft(p), '');
	await turnArrows(p);
	assert.deepEqual((await state()).runs, log.runs);
	for (const name of ['Pin', 'Unpin']) {
		await p.locator('#chat-context-menu-button').click();
		await act(p, '/pin', () => see(p, name).click());
		await p.reload();
		await input(p).waitFor();
	}
	await p.locator('#chat-context-menu-button').click();
	await see(p, 'Pin').waitFor();
	console.log('Closed-browser FIFO, two-stage titles, history and pin/unpin passed.');
	return p;
}

async function settings(p, on) {
	await p.goto(base + '/settings/fork');
	const switches = p.locator('#tab-fork [role=switch]');
	await switches.first().waitFor();
	assert.equal(await switches.count(), 9);
	for (const sw of await switches.all()) {
		assert.equal(await sw.getAttribute('aria-checked'), String(!on));
		await act(p, '/user/settings/update', () => sw.click());
		await until('setting saved', async () => (await sw.isEnabled()) && (await sw.getAttribute('aria-checked')) === String(on));
	}
	await p.reload();
	await switches.first().waitFor();
	assert.equal(await switches.evaluateAll((list, value) => list.filter((s) => s.ariaChecked === value).length, String(on)), 9);
}

async function savedReply(p, id) {
	return p.evaluate(async (id) => {
		const r = await fetch(`/api/v1/chats/${id}`);
		const { chat } = await r.json();
		return Object.values(chat.history.messages).find((m) => m.role === 'assistant');
	}, id);
}

async function startChat(p, prompt) {
	await p.goto(base);
	// A new editor may accept text before it finishes restoring the draft.
	// Wait for this exact edit to sync before submitting once.
	const saved = p.waitForResponse((r) => r.ok() && r.request().method() === 'PUT' &&
		new URL(r.url()).pathname.endsWith('/chats/drafts/new') && r.request().postDataJSON().prompt === prompt);
	await write(p, prompt);
	await saved;
	assert.equal(await draft(p), prompt);
	await act(p, '/chat/completions', () => p.locator('#send-message-button').click());
	await p.waitForURL('**/c/*');
}

async function checkActivity(p, prompt, expected, queueEnabled = false) {
	await startChat(p, prompt);
	const id = new URL(p.url()).pathname.split('/').pop();
	await until('saved reply for ' + prompt, async () => (await savedReply(p, id))?.done);
	const reply = await savedReply(p, id);
	const interrupted = expected === 'interrupted';
	assert.equal(reply.meta.response_interrupted, interrupted);
	assert.equal(reply.meta.queue_incomplete, queueEnabled && interrupted ? true : undefined);
	const status = await p.evaluate(async (id) => {
		const r = await fetch('/api/v1/chats/sidebar/activity', {
			method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ids: [id] })
		});
		return (await r.json())[id]?.status;
	}, id);
	assert.equal(status, expected);
	return reply;
}

async function activityAndHandoffs(p) {
	const setQueue = async (enabled) => {
		await p.goto(base + '/settings/fork');
		const sw = p.locator('#fork-enhancedQueue-control');
		await sw.waitFor();
		assert.equal(await sw.getAttribute('aria-checked'), String(!enabled));
		assert.equal(await p.locator('#fork-sidebarActivity-control').getAttribute('aria-checked'), 'true');
		await act(p, '/user/settings/update', () => sw.click());
		await until('queue preference', async () => (await sw.getAttribute('aria-checked')) === String(enabled) && await sw.isEnabled());
	};
	await setQueue(false);
	// The hold-eof barrier was released earlier. This reply ends after one chunk.
	await checkActivity(p, 'hold-eof', 'interrupted');
	console.log('Truncated reply marked interrupted with enhanced queue disabled.');

	await p.route(base + '/api/chat/completions', (route) => {
		const payload = route.request().postDataJSON();
		payload.features = { ...payload.features, code_interpreter: true };
		payload.params = { ...payload.params, function_calling: 'legacy' };
		return route.continue({ postData: JSON.stringify(payload) });
	});
	for (const enabled of [false, true]) {
		if (enabled) await setQueue(true);
		for (const mode of ['stop', 'eof', 'damaged']) {
			const key = `handoff-${enabled}-${mode}`;
			const start = (await state()).runs.length;
			const reply = await checkActivity(p, key, mode === 'stop' ? 'completed' : 'interrupted', enabled);
			assert.deepEqual((await state()).runs.slice(start), [key, key + '-final']);
			assert.ok(reply.output.some((item) => item.type === 'open_webui:code_interpreter'));
			assert.ok(JSON.stringify(reply.output).includes('final marker'));
			console.log('Verified interpreter handoff:', key);
		}
	}
}

async function optionsAndStop(p) {
	await settings(p, false);
	const traffic = [];
	const record = (req) => {
		if (/\/chats\/(drafts|sidebar\/activity)\b/.test(req.url())) traffic.push(new URL(req.url()).pathname);
	};
	p.on('request', record);
	await p.goto(base);
	await p.locator('#chat-panel-main-chat').waitFor();
	await write(p, 'hold-off');
	await p.locator('#send-message-button').click();
	await until('upstream generation', async () => (await state()).runs.includes('hold-off'));
	await stop(p).waitFor();
	assert.equal(await see(p, 'Active chats only').count(), 0);
	await p.locator('#chat-context-menu-button').click();
	await see(p, 'Rename').waitFor();
	assert.equal(await see(p, 'Pin').count(), 0);
	await p.keyboard.press('Escape');
	await write(p, 'local only');
	await stop(p).waitFor({ state: 'hidden' });
	await act(p, '/cancel', () => p.keyboard.press('Escape'));
	await release('hold-off');
	assert.equal(await draft(p), 'local only');
	p.off('request', record);
	assert.deepEqual(traffic, []);
	await settings(p, true);
	await closeAll();
	console.log('Nine switches off/on, upstream Escape and no draft/activity requests while off passed.');

	const fresh = await open(firefox);
	await send(fresh, 'hold-stop');
	await until('restored generation', async () => (await state()).runs.includes('hold-stop'));
	await stop(fresh).waitFor();
	await write(fresh, 'keep this draft');
	await fresh.keyboard.press('Escape');
	await stop(fresh).waitFor();
	await fresh.locator('#send-message-button').waitFor();
	await act(fresh, '/cancel', () => stop(fresh).click());
	await stop(fresh).waitFor({ state: 'hidden' });
	assert.equal(await draft(fresh), 'keep this draft');
	await release('hold-stop');
	assert.deepEqual((await state()).runs, ['hold-first', 'corrected second', 'third', 'hold-off', 'hold-stop']);
	console.log('Protected Escape, explicit Stop and draft preservation passed.');
}

async function offlineQueue() {
	const p = await open(chromium, base, {
		isMobile: true, hasTouch: true, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2
	});
	const session = await p.context().newCDPSession(p);
	const start = (await state()).runs.length;
	const prompts = ['hold-mobile', 'after-thaw-A', 'after-thaw-B'];
	for (const prompt of prompts) {
		await write(p, prompt);
		await act(p, '/chat/completions', () => p.locator('#send-message-button').tap());
		if (prompt === 'hold-mobile') {
			await p.waitForURL('**/c/*');
			await stop(p).waitFor();
			await until('provider barrier', async () => (await state()).runs.at(-1) === prompt);
		} else {
			await p.locator('form li').filter({ hasText: prompt }).waitFor();
		}
	}
	const saved = p.waitForResponse((r) => r.ok() && r.request().method() !== 'GET' &&
		new URL(r.url()).pathname.includes('/chats/drafts') && r.request().postData()?.includes('remains unsent'));
	await write(p, 'remains unsent');
	await saved;
	await p.context().setOffline(true);
	try {
		await session.send('Page.setWebLifecycleState', { state: 'frozen' });
		await release('hold-mobile');
		await until('drain while offline', async () => (await state()).finished.includes('after-thaw-B'));
		assert.deepEqual((await state()).runs.slice(start), prompts);
	} finally {
		await p.context().setOffline(false);
		await session.send('Page.setWebLifecycleState', { state: 'active' });
	}
	for (const prompt of prompts) await see(p, `Fixture reply for ${prompt}`).waitFor();
	assert.equal(await p.locator('form li').count(), 0);
	assert.equal(await draft(p), 'remains unsent');
	await p.reload();
	await until('preserved draft', async () => (await draft(p)) === 'remains unsent');
	const trigger = button(p, 'Chat controls');
	for (const key of ['Escape', 'Enter']) {
		await trigger.press('Enter');
		const close = button(p, 'Close chat controls');
		await close.waitFor();
		// The mobile trap sets initial focus asynchronously. Wait until the
		// drawer owns focus before exercising the real keyboard target.
		const drawer = p.getByRole('dialog', { name: 'Chat controls' });
		await until('drawer active', () => drawer.evaluate((el) => el.contains(document.activeElement)));
		const target = key === 'Escape' ? drawer.locator('textarea[aria-label="System Prompt"]') : close;
		await target.focus();
		assert.ok(await target.evaluate((el) => el === document.activeElement));
		console.log('Closing drawer with', key);
		await p.keyboard.press(key);
		await close.waitFor({ state: 'hidden' });
		await until('drawer returns focus', () => trigger.evaluate((el) => document.activeElement === el));
	}
	assert.deepEqual((await state()).runs.slice(start), prompts);
	console.log('Frozen mobile Chromium: offline FIFO, reconnect without reload and draft persistence passed.');
}

try {
	await optionsAndStop(await queue());
	await closeAll();
	const tab = await open(chromium);
	await send(tab, 'hold-eof');
	await until('partial stream', async () => (await state()).runs.at(-1) === 'hold-eof');
	await act(tab, '/chat/completions', () => send(tab, 'after-eof'));
	await release('hold-eof');
	await button(tab, 'Resume queue').waitFor();
	await tab.reload();
	await button(tab, 'Resume queue').waitFor();
	assert.equal((await state()).runs.at(-1), 'hold-eof');
	await button(tab, 'Resume queue').click();
	await see(tab, 'Fixture reply for after-eof').waitFor();
	assert.deepEqual((await state()).runs.slice(5), ['hold-eof', 'after-eof']);
	console.log('Truncated stream paused across reload, explicit resume ran once.');
	await closeAll();
	await offlineQueue();
	await closeAll();
	await activityAndHandoffs(await open(chromium));
	await closeAll();
	await cancelAndResume(await open(chromium));
	await closeAll();
	await safety(await open(chromium), { base, provider, state, release, until, act, button, see, send, startChat });
	await closeAll();
	await reopenedHistory(await open(chromium));
	assert.deepEqual(errors, []);
} catch (e) {
	console.error('Browser errors:', errors);
	for (const browser of browsers) {
		for (const ctx of browser.contexts()) {
			for (const p of ctx.pages()) console.error(p.url(), (await p.locator('body').innerText()).slice(-900));
		}
	}
	throw e;
} finally {
	await closeAll();
}
