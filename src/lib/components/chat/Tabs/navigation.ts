import { goto } from '$app/navigation';
import { pageTabKey, removeTab, setMainChatTab, type TabsState } from './tabs';

export type PageRequest = { href: string; label: string; inSplit?: boolean; replace?: boolean };

// All page links, including callers without a fallback, enter through openPageTab.
export function navigatePage(
	request: PageRequest,
	classic: boolean,
	open: (request: PageRequest) => void
) {
	if (!classic) return open(request);
	const url = new URL(request.href, location.origin);
	if (url.origin !== location.origin || !pageTabKey(url)) return;
	const href = url.pathname + url.search + url.hash;
	if (request.replace) void goto(href, { replaceState: true });
	else void goto(href);
}

// Project only the tool drawer. Never delete an upstream layout on a preference change.
export function panelTabs(state: TabsState, classic: boolean): TabsState {
	if (!classic) return state;
	let panels = setMainChatTab(state, false);
	for (const tab of panels.tabs) {
		if (tab.kind === 'page' || (tab.kind === 'chat' && !tab.parentChatId)) {
			panels = removeTab(panels, tab.id);
		}
	}
	return panels;
}

export function startChat(folderId?: string, draft?: { taskId: string; prompt: string }) {
	if (!folderId) return goto('/');
	const href = `/folders/${encodeURIComponent(folderId)}?new-chat=true`;
	if (!draft) return goto(href);
	// Keep the task description out of the URL and request logs.
	return goto(`${href}&task=${encodeURIComponent(draft.taskId)}`, {
		state: { taskPrompt: draft.prompt }
	});
}
