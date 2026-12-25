import { getAllTags, getChatPinnedStatusById, toggleChatPinnedStatusById } from '$lib/apis/chats';
import { tags } from '$lib/stores';
import { refreshSidebar } from '$lib/stores/chatList';
import { movePin } from '$lib/stores/pins';
import { getAccessToken } from '$lib/stores/session';
import { isSavedChatId } from '$lib/utils/chatId';

export async function refreshChatMenus() {
	await Promise.all([
		refreshSidebar(getAccessToken()),
		getAllTags(getAccessToken()).then((value) => tags.set(value))
	]);
}

export async function toggleChatPin(
	chatId: string,
	onPinChange?: (chat: { pinned: boolean; folder_id: string | null }) => void | Promise<void>
) {
	const chat = await toggleChatPinnedStatusById(getAccessToken(), chatId);
	try {
		if (!onPinChange && typeof chat?.pinned !== 'boolean') throw new Error('Invalid pin response');
		if (chat.pinned) await movePin(getAccessToken(), chatId);
	} finally {
		// The pin already changed, even if saving its order failed.
		if (!onPinChange) await refreshChatMenus();
	}
	await onPinChange?.(chat);
}

// A dropdown closes on selection and can reopen before its write finishes.
const pending = new Map<string, Promise<void>>();

// The chat menu passes readOnly for non-owners, even when they may reply or rename.
export function openChatPin(
	chatId: string,
	enabled: boolean,
	readOnly: boolean,
	temporary: boolean,
	isCurrent: (id: string) => boolean = () => true
) {
	if (!enabled || readOnly || temporary || !isSavedChatId(chatId) || !isCurrent(chatId))
		return null;
	const read = async () => {
		if (!isCurrent(chatId)) throw new Error('Chat changed');
		const value = await getChatPinnedStatusById(getAccessToken(), chatId);
		if (value === null) return false; // Legacy nullable column, unpinned upstream.
		if (typeof value !== 'boolean') throw new Error('Invalid pin status');
		return value;
	};
	const pinned = pending.get(chatId)?.then(read, read) ?? read();
	const apply = async () => {
		// The upstream API toggles unconditionally. Don't undo a change made since open.
		const shown = await pinned;
		const current = await read();
		if (!isCurrent(chatId)) return;
		if (current !== shown) return refreshChatMenus();
		await toggleChatPin(chatId);
	};
	return {
		pinned,
		toggle() {
			const current = pending.get(chatId);
			if (current) return current;
			const request = apply().finally(() => pending.delete(chatId));
			pending.set(chatId, request);
			return request;
		}
	};
}
