import { goto } from '$app/navigation';
import { parseSettingsPath } from '$lib/utils/settings-routes';
import { mainChatTabId, pageTabKey, removeTab, setMainChatTab, type TabsState } from './tabs';

export type PageRequest = { href: string; label: string; inSplit?: boolean; replace?: boolean };

// Only return a target when the upstream tab handler should continue.
export function navigatePage(request: PageRequest, classic: boolean): URL | undefined {
	const url = new URL(request.href, location.origin);
	if (url.origin !== location.origin || !pageTabKey(url)) return;
	if (!classic) return url;
	const href = url.pathname + url.search + url.hash;
	if (request.replace) void goto(href, { replaceState: true });
	else void goto(href);
}

// Upstream tab entries can have a browser address different from the mounted route.
// Promote that address in place: pushing here would trap Back on the same entry.
export function classicHistory(wasClassic: boolean, onEnter?: () => void) {
	let pending = false;
	return (classic: boolean, settingsOpen: boolean, tabChanged: boolean, mainHref: string) => {
		if (classic !== wasClassic) {
			wasClassic = classic;
			pending = classic;
			if (classic) onEnter?.();
		}
		if (!classic || (!pending && !tabChanged)) return;
		// Settings pushes a shallow address before the store necessarily reflects the entry.
		if (settingsOpen || parseSettingsPath(location.pathname)) return;
		pending = false;
		if (location.pathname === new URL(mainHref, location.origin).pathname) return;
		navigatePage({ href: location.href, label: '', replace: true }, classic);
	};
}

// Project only the tool drawer. Never delete an upstream layout on a preference change.
export function panelTabs(state: TabsState, classic: boolean): TabsState {
	if (!classic) return state;
	const sources = new Set([mainChatTabId]);
	for (const tab of state.tabs) {
		if (tab.kind === 'chat' && tab.parentChatId) sources.add(tab.id);
	}
	let panels = setMainChatTab(state, false);
	for (const tab of panels.tabs) {
		if (
			tab.kind === 'page' ||
			(tab.kind === 'chat' && !tab.parentChatId) ||
			(tab.sourceTabId && !sources.has(tab.sourceTabId))
		) {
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
