import { beforeEach, expect, it, vi } from 'vitest';
import { goto } from '$app/navigation';
import { selectedFolder, settings } from '$lib/stores';
import { openFolderChat } from './folderChat';
import type { WorkspaceChat } from '$lib/utils/folders';

vi.mock('$app/navigation', () => ({ goto: vi.fn() }));
vi.mock('$lib/stores/folderStates', () => ({ updateFolderChatLists: vi.fn() }));
vi.mock('$lib/stores', async () => {
	const { writable } = await import('svelte/store');
	return { socket: writable(null), selectedFolder: { set: vi.fn() }, settings: writable({}) };
});

const chat = { id: '123', title: 'Example' } as WorkspaceChat;
const layout = { openPageTab: vi.fn(), openProfile: vi.fn() };
beforeEach(() => {
	vi.clearAllMocks();
	settings.set({});
});

it('opens a folder chat in place by default', () => {
	openFolderChat(chat, layout);
	expect(goto).toHaveBeenCalledWith('/c/123');
	expect(selectedFolder.set).toHaveBeenCalledWith(null);
	expect(layout.openPageTab).not.toHaveBeenCalled();
});

it('retains upstream folder tabs when disabled', () => {
	settings.set({ fork: { classicNavigation: false } });
	openFolderChat(chat, layout);
	expect(layout.openPageTab).toHaveBeenCalledWith({ href: '/c/123', label: 'Example' });
	expect(selectedFolder.set).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
});

it.each([true, false])('respects browser gestures and cancellation (classic=%s)', (classicNavigation) => {
	settings.set({ fork: { classicNavigation } });
	const preventDefault = vi.fn();
	for (const modifier of [
		{ ctrlKey: true }, { metaKey: true }, { shiftKey: true }, { button: 1 },
		...(classicNavigation ? [{ altKey: true }, { defaultPrevented: true }] : [])
	]) {
		openFolderChat(chat, layout, {
			button: 0, ...modifier, target: { closest: () => true }, preventDefault
		} as unknown as MouseEvent);
	}
	expect(preventDefault).not.toHaveBeenCalled();
	expect(layout.openPageTab).not.toHaveBeenCalled();
	expect(selectedFolder.set).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
});

it('preserves upstream Alt-click handling with classic navigation disabled', () => {
	settings.set({ fork: { classicNavigation: false } });
	openFolderChat(chat, layout, {
		button: 0, altKey: true, preventDefault: vi.fn()
	} as unknown as MouseEvent);
	expect(layout.openPageTab).toHaveBeenCalledWith({ href: '/c/123', label: 'Example' });
});

it('leaves modified links to the browser', () => {
	const preventDefault = vi.fn();
	openFolderChat(chat, layout, {
		ctrlKey: true,
		target: { closest: () => true },
		preventDefault
	} as unknown as MouseEvent);
	expect(preventDefault).not.toHaveBeenCalled();
	expect(layout.openPageTab).not.toHaveBeenCalled();
	expect(goto).not.toHaveBeenCalled();
});
