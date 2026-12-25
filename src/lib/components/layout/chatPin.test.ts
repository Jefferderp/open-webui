import { beforeEach, expect, it, vi } from 'vitest';
import { getAllTags, getChatPinnedStatusById, toggleChatPinnedStatusById } from '$lib/apis/chats';
import { tags } from '$lib/stores';
import { refreshSidebar } from '$lib/stores/chatList';
import { movePin } from '$lib/stores/pins';
import { openChatPin, toggleChatPin } from './chatPin';

vi.mock('$lib/stores/session', () => ({ getAccessToken: () => 'session' }));
vi.mock('$lib/stores/pins', () => ({ movePin: vi.fn() }));
vi.mock('$lib/stores/chatList', () => ({ refreshSidebar: vi.fn() }));
vi.mock('$lib/stores', () => ({ tags: { set: vi.fn() } }));
vi.mock('$lib/apis/chats', () => ({
	getAllTags: vi.fn(async () => ['work']),
	getChatPinnedStatusById: vi.fn(),
	toggleChatPinnedStatusById: vi.fn()
}));

beforeEach(() => {
	vi.clearAllMocks();
});

it.each([
	['saved', false, false, false],
	['saved', true, true, false],
	['saved', true, false, true],
	['', true, false, false],
	['temporary:1', true, false, false],
	['local:1', true, false, false],
	['folder:1', true, false, false],
	['channel:1', true, false, false]
] as const)(
	'hides pin and skips lookup for %s (enabled=%s readonly=%s temporary=%s)',
	(id, enabled, readonly, temporary) => {
		expect(openChatPin(id, enabled, readonly, temporary)).toBeNull();
		expect(getChatPinnedStatusById).not.toHaveBeenCalled();
	}
);

it.each([true, false])(
	'reads current status and uses server result pinned=%s to order and refresh',
	async (pinned) => {
		vi.mocked(getChatPinnedStatusById).mockResolvedValue(!pinned);
		vi.mocked(toggleChatPinnedStatusById).mockResolvedValue({ pinned, folder_id: 'folder' });
		const action = openChatPin('saved', true, false, false);
		expect(await action?.pinned).toBe(!pinned);
		expect(getChatPinnedStatusById).toHaveBeenCalledWith('session', 'saved');
		await action?.toggle();
		expect(toggleChatPinnedStatusById).toHaveBeenCalledWith('session', 'saved');
		if (pinned) expect(movePin).toHaveBeenCalledWith('session', 'saved');
		else expect(movePin).not.toHaveBeenCalled();
		expect(refreshSidebar).toHaveBeenCalledWith('session');
		expect(getAllTags).toHaveBeenCalledWith('session');
		expect(tags.set).toHaveBeenCalledWith(['work']);
	}
);

it('preserves the sidebar callback and its folder information', async () => {
	const result = { pinned: false, folder_id: 'folder' };
	vi.mocked(toggleChatPinnedStatusById).mockResolvedValue(result);
	const onPinChange = vi.fn();
	await toggleChatPin('saved', onPinChange);
	expect(onPinChange).toHaveBeenCalledWith(result);
	expect(refreshSidebar).not.toHaveBeenCalled();
});

it('does not reorder or refresh after a failed toggle', async () => {
	vi.mocked(toggleChatPinnedStatusById).mockRejectedValue(new Error('denied'));
	await expect(toggleChatPin('saved')).rejects.toThrow('denied');
	expect(movePin).not.toHaveBeenCalled();
	expect(refreshSidebar).not.toHaveBeenCalled();
});
