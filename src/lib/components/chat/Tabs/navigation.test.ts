import { beforeEach, expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { createTabsState, openTab, setMainChatTab } from './tabs';
import { navigatePage, panelTabs, startChat } from './navigation';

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
	const open = vi.fn();
	navigatePage(request, true, open);
	expect(goto).toHaveBeenCalledWith(href);
	expect(open).not.toHaveBeenCalled();
	navigatePage(request, false, open);
	expect(open).toHaveBeenCalledWith(request);
	expect(goto).toHaveBeenCalledTimes(1);
});

it.each(['https://other.test/notes/1', '/not-a-tab'])(
	'does not expand allowed tab targets to %s',
	(href) => {
		const open = vi.fn();
		navigatePage({ href, label: '' }, true, open);
		expect(open).not.toHaveBeenCalled();
		expect(goto).not.toHaveBeenCalled();
	}
);

it('keeps tools but does not mount restored navigation tabs or erase the saved layout', () => {
	let state = setMainChatTab(createTabsState(), true);
	state = openTab(state, { id: 'files', kind: 'files', label: 'Files' });
	state = openTab(state, { id: 'note', kind: 'page', label: 'Note', href: '/notes/a' });
	state = openTab(state, { id: 'chat', kind: 'chat', label: 'Chat', chatId: '1' });
	const original = structuredClone(state);
	const panels = panelTabs(state, true);
	expect(panels.tabs.map((tab) => tab.id)).toEqual(['files']);
	expect(panels.activeId).toBe('files');
	expect(panelTabs(state, false)).toEqual(original);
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
