import { readFileSync } from 'node:fs';
import { transformSync } from 'esbuild';
import { expect, it } from 'vitest';
import { queueModelLabel } from '../../src/lib/components/chat/queueModels';

// Exercise the actual composer through request construction without booting the app.
const chat = readFileSync('src/lib/components/chat/Chat.svelte', 'utf8');
const handlers = ['captureQueueModels', 'submitPrompt', 'sendMessage', 'submitHandler', 'processNextInQueue', 'nextBatch', 'sendQueuedMessageNow', 'sendMessageSocket', 'getFeatures', 'getStopTokens', 'getRequestSelection', 'askFile'];
const body = handlers.map((name) => {
	const start = chat.indexOf(`\n\tconst ${name} =`);
	if (start < 0) throw Error(name);
	return chat.slice(start, chat.indexOf('\n\t};', start) + 4);
}).join('\n');
const { code } = transformSync(body, { loader: 'ts' });

it('projects only the execution ID from optimistic, reloaded and browser rows; OFF hides it', () => {
	const projection = chat.slice(chat.indexOf('$: messageQueue ='), chat.indexOf('$: managedQueue ='));
	const project = Function('env', `let messageQueue; with(env) { ${transformSync(projection, { loader: 'ts' }).code} } return messageQueue;`);
	const env = {
		queueModelLabel, enhancedQueue: true, $chatId: 'c',
		backendQueue: [
			{ id: '1', models: ['A', 'extra'], content: 'one' },
			{ id: '2', model: 'org/B:latest', models: ['A'], meta: { queue_settings: 'private' } },
			{ id: '3', model: { key: 'private' } },
			{ id: '4', model: 'https://host?key=private' },
			{ id: '5', model: 'sk-private' }
		],
		$chatRequestQueues: { c: [{ id: '6', modelIds: ['C', 'D'], selection: { system: 'private' } }] }
	};
	expect(project(env).map((row) => row.modelLabel)).toEqual(['A', 'org/B:latest', null, null, null, 'C, D']);
	expect(JSON.stringify(project(env))).not.toContain('private');
	env.enhancedQueue = false;
	expect(project(env).every((row) => row.modelLabel === undefined)).toBe(true);
});

function composer(enhancedQueue = true, local = false) {
	const reply = { id: 'r', role: 'assistant', done: false, childrenIds: [] };
	const history = { currentId: 'r', messages: { r: reply } };
	const sent = [];
	const requests = [];
	const models = ['A', 'B', 'C'].map((id) => ({ id }));
	const noop = () => {};
	let n = 0;
	const env = {
		enhancedQueue, history, selectedModels: ['A'], atSelectedModel: undefined,
		$models: models, selectedModelIds: ['A'], $user: {}, $chatId: 'c', $settings: {},
		getModel: (id) => models.find((m) => m.id === id), getChatId: () => 'c',
		usesBackendQueue: () => !local, backendQueue: [], processingQueueChats: new Set(),
		$chatRequestQueues: {}, chatRequestQueues: { update: (fn) => env.$chatRequestQueues = fn(env.$chatRequestQueues) },
		embedded: false, processing: '', emitTyping: noop, equal: () => true, forkHandler: null,
		canUseMachine: true, pendingOAuthTools: [], files: [], chatFiles: [], chatVariables: {},
		getChatVariablesForm: () => ({ conflicts: [] }), $config: {}, blurMobileInput: noop,
		opensFolderTab: () => false, syncedDraft: null, messageInput: null, prompt: '',
		uuidv4: () => String(++n), $voiceCall: false, saveSessionSelectedModels: noop,
		tick: noop, stopResponse: () => reply.done = true, autoScroll: false, scrollToBottom: noop,
		getMessageStream: noop, getChatEventEmitter: noop, createMessagesList: () => [],
		params: {}, selectedToolIds: [], selectedSkillIds: [], selectedFilterIds: [],
		$temporaryChat: local, $selectedFolder: null, draftFolderId: null, branchPointMessageId: null,
		$selectedMachineId: null, machineContext: null, machineIdOf: (file) => file?.machine_id,
		isMachineAvailable: () => true, chat: null, fullWidthTabs: false, $showTabs: false,
		imageGenerationEnabled: false, videoGenerationEnabled: false, codeInterpreterEnabled: false,
		webSearchActive: false, bridge: null, eventTarget: { dispatchEvent: noop },
		getAccessToken: noop, getPromptVariables: noop, sessionId: 'session', WEBUI_BASE_URL: '',
		isTemporaryChatId: () => local, shouldAutoScrollResponse: noop, onToolCallResolved: noop,
		messageStreams: {}, acknowledgedQueueMeta: new WeakSet(),
		generateOpenAIChatCompletion: async (_, request) => {
			requests.push(request);
			sent.push([request.model, request.user_message.models, request.message_ids.map((m) => m.model_id)]);
			return { queued: !!request.queue };
		}
	};
	const api = Function('env', `with (env) { ${code}; return { submitHandler, processNextInQueue, sendQueuedMessageNow, askFile }; }`)(env);
	return { ...api, env, sent, requests, reply };
}

it('pins each pending turn before chat setup, including @ overrides and in-place changes', async () => {
	const { env, sent, submitHandler } = composer();
	const first = submitHandler('A');
	env.selectedModels[0] = 'B';
	await first;
	const second = submitHandler('B');
	env.selectedModels = ['A'];
	env.atSelectedModel = { id: 'C' };
	await second;
	await submitHandler('C');
	expect(sent).toEqual(['A', 'B', 'C'].map((id) => [id, [id], [id]]));
});

it.each(['auto', 'now'])('keeps browser queue choices on %s submission', async (mode) => {
	const c = composer(true, true);
	const e = c.env;
	e.$config.features = { enable_tools: true, enable_functions: true, enable_tool_servers: true,
		enable_image_generation: true, enable_code_interpreter: true, enable_web_search: true };
	e.$user.role = 'admin';
	e.$settings.params = { model_controls: { A: { style: 'first' } }, temperature: 0.5 };
	e.$settings.system = 'first';
	e.params = { stop: ['end'], stream_response: false, temperature: null };
	e.selectedToolIds.push('tool');
	e.selectedSkillIds.push('skill');
	e.selectedFilterIds.push('filter');
	e.imageGenerationEnabled = e.codeInterpreterEnabled = e.webSearchActive = true;
	e.selectedImageModelId = 'image';
	e.chatVariables.topic = 'one';
	await c.submitHandler('A');
	e.$settings.params.model_controls.A.style = 'later';
	e.$settings.params.temperature = 1;
	e.params.stop[0] = 'halt';
	e.params.system = 'second';
	e.params.stream_response = true;
	e.selectedToolIds.length = e.selectedSkillIds.length = e.selectedFilterIds.length = 0;
	e.imageGenerationEnabled = e.codeInterpreterEnabled = e.webSearchActive = false;
	e.$selectedMachineId = 'machine';
	e.chatVariables.topic = 'two';
	c.env.selectedModels[0] = 'B';
	await c.submitHandler('B');
	e.params.system = 'live';
	e.selectedToolIds.push('live');
	e.$selectedMachineId = 'other';
	e.chatVariables.topic = 'live';
	c.env.selectedModels = ['C'];
	c.reply.done = true;
	if (mode === 'auto') await c.processNextInQueue('c');
	else await c.sendQueuedMessageNow(c.env.$chatRequestQueues.c[1].id);
	const id = mode === 'auto' ? 'A' : 'B';
	expect(c.sent[0]).toEqual([id, [id], [id]]);
	const first = mode === 'auto';
	const request = c.requests[0];
	expect(request.messages).toEqual([{ role: 'system', content: first ? 'first' : 'second' }]);
	expect(request.params.stop).toEqual([first ? 'end' : 'halt']);
	expect(request.params.temperature).toBe(first ? 0.5 : 1);
	if (first) expect(request.params.model_controls.A.style).toBe('first');
	expect(request.stream).toBe(!first);
	expect(request.tool_ids).toEqual(first ? ['tool'] : []);
	expect(request.skill_ids).toEqual(first ? ['skill'] : undefined);
	expect(request.filter_ids).toEqual(first ? ['filter'] : undefined);
	expect(request.machine_id).toBe(first ? null : 'machine');
	expect(request.chat_variables.topic).toBe(first ? 'one' : 'two');
	expect(request.features).toMatchObject({ image_generation: first ? { model: 'image' } : false,
		code_interpreter: first, web_search: first });
	expect(request.user_message).not.toHaveProperty('selection');
	expect(e.params.system).toBe('live');
	expect(e.selectedToolIds).toEqual(['live']);
	expect(c.env.selectedModels).toEqual(['C']);
});

it('keeps file requests pinned without bypassing current permissions', async () => {
	const c = composer(true, true);
	const e = c.env;
	e.$config.features = { enable_tools: true, enable_video_generation: true };
	e.$user.role = 'admin';
	e.videoGenerationEnabled = true;
	e.selectedVideoModelId = 'video';
	e.selectedToolIds.push('tool');
	await c.askFile('read', { type: 'filesystem' });
	e.$user.role = 'user';
	e.$config.features.enable_tools = false;
	e.params.system = 'later';
	c.reply.done = true;
	await c.processNextInQueue('c');
	expect(c.requests[0].messages).toBeUndefined();
	expect(c.requests[0].tool_ids).toEqual([]);
	expect(c.requests[0].features.video_generation).toBe(false);
});

it('OFF keeps upstream local batching and send-time model choice', async () => {
	const c = composer(false, true);
	await c.submitHandler('one');
	await c.submitHandler('two');
	c.env.selectedModels = ['B'];
	c.env.params.system = 'later';
	c.reply.done = true;
	await c.processNextInQueue('c');
	expect(c.requests[0].messages[0].content).toBe('later');
	expect(c.sent).toEqual([['B', ['B'], ['B']]]);
	expect(c.env.$chatRequestQueues.c).toEqual([]);
});
