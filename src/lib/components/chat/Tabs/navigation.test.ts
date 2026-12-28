import { beforeEach, expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { createTabsState, mainChatTabId, openTab, openTabInSplit, setMainChatTab } from './tabs';
import { classicHistory, navigatePage, panelTabs, startChat } from './navigation';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
const origin = 'https://webui.test';
beforeEach(() => {
	vi.clearAllMocks();
	vi.stubGlobal('location', new URL(origin));
});

it.each([
	'/c/1?message=2#top',
	'/workspace/models/edit?id=3',
	'/notes/4',
	'/?model=5',
	'/channels/6',
	'/library'
])('routes %s instead of opening a split, except in upstream mode', (href) => {
	const request = { href, label: 'title', inSplit: true };
	expect(navigatePage(request, true)).toBeUndefined();
	expect(goto).toHaveBeenCalledWith(href);
	expect(navigatePage(request, false)?.href).toBe(origin + href);
	expect(goto).toHaveBeenCalledTimes(1);
});

it('replaces the addressed page without adding a history entry', () => {
	navigatePage({ href: `${origin}/notes/1?edit#top`, label: '', replace: true }, true);
	expect(goto).toHaveBeenCalledWith('/notes/1?edit#top', { replaceState: true });
});

it.each(['https://other.test/notes/1', '/not-a-tab', '/workspace/functions'])(
	'does not expand allowed tab targets to %s',
	(href) => {
		expect(navigatePage({ href, label: '' }, true)).toBeUndefined();
		expect(navigatePage({ href, label: '' }, false)).toBeUndefined();
		expect(goto).not.toHaveBeenCalled();
	}
);

it('keeps tools but does not mount restored navigation tabs or erase the saved layout', () => {
	let state = setMainChatTab(createTabsState(), true);
	state = openTabInSplit(state, { id: 'files', kind: 'files', label: 'Files' });
	state = openTab(state, { id: 'note', kind: 'page', label: 'Note', href: '/notes/a' });
	state = openTab(state, { id: 'chat', kind: 'chat', label: 'Chat', chatId: '1' });
	const original = structuredClone(state);
	const panels = panelTabs(state, true);
	expect(panels.tabs.map((tab) => tab.id)).toEqual(['files']);
	expect(panels.groups.map((group) => group.tabIds)).toEqual([['files']]);
	expect(panels.activeId).toBe('files');
	expect(panelTabs(state, false)).toBe(state);
	expect(state).toEqual(original);
});

it('hides panels tied to unmounted chats without hiding the main or /side tools', () => {
	let state = setMainChatTab(createTabsState(), true);
	state = openTab(state, { id: 'hidden', kind: 'chat', label: 'Hidden', chatId: '1' });
	state = openTab(state, { id: 'side', kind: 'chat', label: 'Side', parentChatId: '2' });
	for (const sourceTabId of [mainChatTabId, 'side', 'hidden']) {
		for (const kind of ['preview', 'overview'] as const) {
			state = openTab(state, { id: `${kind}:${sourceTabId}`, kind, label: kind, sourceTabId });
		}
	}
	const drawer = panelTabs(state, true);
	expect(drawer.tabs.map(({ id }) => id)).toEqual([
		'side', `preview:${mainChatTabId}`, `overview:${mainChatTabId}`, 'preview:side', 'overview:side'
	]);
	expect(drawer.activeId).toBe('overview:side');
	expect(panelTabs(state, false).activeId).toBe('overview:hidden');
});

it('waits for shallow Back from settings even when the workspace tab token stays the same', () => {
	const follow = classicHistory(false);
	vi.stubGlobal('location', new URL('/settings/fork', origin));
	follow(true, false, false, '/'); // address changed before the settings flag arrived
	follow(true, true, false, '/');
	expect(goto).not.toHaveBeenCalled();
	vi.stubGlobal('location', new URL('/notes/1', origin));
	follow(true, false, false, '/');
	follow(true, false, false, '/');
	expect(goto).toHaveBeenCalledTimes(1);
	expect(goto).toHaveBeenCalledWith('/notes/1', { replaceState: true });
	vi.stubGlobal('location', new URL('/notes/2', origin));
	follow(true, false, true, '/');
	expect(goto).toHaveBeenLastCalledWith('/notes/2', { replaceState: true });
	follow(false, false, true, '/');
	expect(goto).toHaveBeenCalledTimes(2);
});

it('routes the addressed workspace tab on return from settings, not the hidden main pane', () => {
	const follow = classicHistory(false);
	const resume = (path: string, classic: boolean, settings = false) => {
		vi.stubGlobal('location', new URL(path, origin));
		follow(classic, settings, true, '/folders/project');
	};
	resume('/notes/1', false);
	resume('/settings/fork', true, true);
	resume('/folders/project', true);
	expect(goto).not.toHaveBeenCalled();
	resume('/notes/1?view=edit#selection', true);
	expect(goto).toHaveBeenCalledWith('/notes/1?view=edit#selection', { replaceState: true });
	resume('/c/1', true);
	expect(goto).toHaveBeenLastCalledWith('/c/1', { replaceState: true });
});

it('starts chats in the current page and retains folder and task context', () => {
	startChat();
	expect(goto).toHaveBeenCalledWith('/');
	startChat('project');
	expect(goto).toHaveBeenCalledWith('/folders/project?new-chat=true');
	startChat('project', { taskId: 'task', prompt: 'details' });
	expect(goto).toHaveBeenLastCalledWith('/folders/project?new-chat=true&task=task', {
		state: { taskPrompt: 'details' }
	});
});
