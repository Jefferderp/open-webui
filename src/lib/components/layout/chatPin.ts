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
	onPinChange: (chat: {
		pinned: boolean;
		folder_id: string | null;
	}) => void | Promise<void> = refreshChatMenus
) {
	const chat = await toggleChatPinnedStatusById(getAccessToken(), chatId);
	if (chat.pinned) await movePin(getAccessToken(), chatId);
	await onPinChange(chat);
}

// The chat menu passes readOnly for non-owners, even when they may reply or rename.
export function openChatPin(
	chatId: string,
	enabled: boolean,
	readOnly: boolean,
	temporary: boolean
) {
	if (!enabled || readOnly || temporary || !isSavedChatId(chatId)) return null;
	return {
		pinned: getChatPinnedStatusById(getAccessToken(), chatId),
		toggle: () => toggleChatPin(chatId)
	};
}
