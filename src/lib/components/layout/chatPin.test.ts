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

it.each([true, false])(
	'does not reverse a change to pinned=%s made after opening',
	async (pinned) => {
		vi.mocked(getChatPinnedStatusById).mockResolvedValueOnce(!pinned).mockResolvedValue(pinned);
		const action = openChatPin('saved', true, false, false)!;
		expect(await action.pinned).toBe(!pinned);
		await action.toggle();
		expect(toggleChatPinnedStatusById).not.toHaveBeenCalled();
		expect(movePin).not.toHaveBeenCalled();
		expect(refreshSidebar).toHaveBeenCalledWith('session');
	}
);

it('shares a pending action and waits for it before reading a reopened menu', async () => {
	let pinned = false;
	vi.mocked(getChatPinnedStatusById).mockImplementation(async () => pinned);
	vi.mocked(toggleChatPinnedStatusById).mockImplementation(async () => ({
		pinned: (pinned = !pinned)
	}));
	const action = openChatPin('saved', true, false, false)!;
	await action.pinned;
	const first = action.toggle();
	const duplicate = action.toggle();
	const reopened = openChatPin('saved', true, false, false)!;
	await Promise.all([first, duplicate]);
	expect(toggleChatPinnedStatusById).toHaveBeenCalledTimes(1);
	expect(await reopened.pinned).toBe(true);
});

it('releases the pending action after failure so a reopened menu can retry', async () => {
	vi.mocked(getChatPinnedStatusById).mockResolvedValue(false);
	vi.mocked(toggleChatPinnedStatusById)
		.mockRejectedValueOnce(new Error('offline'))
		.mockResolvedValue({ pinned: true });
	const action = openChatPin('saved', true, false, false)!;
	const first = action.toggle();
	const reopened = openChatPin('saved', true, false, false)!;
	await expect(first).rejects.toThrow('offline');
	expect(await reopened.pinned).toBe(false);
	await reopened.toggle();
	expect(movePin).toHaveBeenCalledTimes(1);
});

it('stops before writing when the chat or access changes during revalidation', async () => {
	let current = true;
	vi.mocked(getChatPinnedStatusById)
		.mockResolvedValueOnce(false)
		.mockImplementationOnce(async () => {
			current = false;
			return false;
		});
	const action = openChatPin('saved', true, false, false, () => current)!;
	await action.toggle();
	expect(toggleChatPinnedStatusById).not.toHaveBeenCalled();
	expect(openChatPin('saved', true, false, false, () => current)).toBeNull();
	expect(getChatPinnedStatusById).toHaveBeenCalledTimes(2);
});

it('rejects invalid status instead of offering a blind toggle; the next lookup can recover', async () => {
	vi.mocked(getChatPinnedStatusById).mockResolvedValueOnce('false').mockResolvedValue(null);
	await expect(openChatPin('saved', true, false, false)!.pinned).rejects.toThrow();
	expect(toggleChatPinnedStatusById).not.toHaveBeenCalled();
	// Upstream treats legacy NULL as unpinned.
	expect(await openChatPin('saved', true, false, false)!.pinned).toBe(false);
});

it('refreshes after a committed pin even if ordering fails', async () => {
	vi.mocked(getChatPinnedStatusById).mockResolvedValue(false);
	vi.mocked(toggleChatPinnedStatusById).mockResolvedValue({ pinned: true });
	vi.mocked(movePin).mockRejectedValueOnce(new Error('order'));
	await expect(openChatPin('saved', true, false, false)!.toggle()).rejects.toThrow('order');
	expect(refreshSidebar).toHaveBeenCalledWith('session');
	expect(tags.set).toHaveBeenCalledWith(['work']);
});

it('does not order an invalid write response, and a fresh lookup can recover', async () => {
	vi.mocked(getChatPinnedStatusById).mockResolvedValue(false);
	vi.mocked(toggleChatPinnedStatusById).mockResolvedValue({ pinned: 'false' });
	await expect(openChatPin('saved', true, false, false)!.toggle()).rejects.toThrow();
	expect(movePin).not.toHaveBeenCalled();
	vi.mocked(getChatPinnedStatusById).mockResolvedValue(true);
	expect(await openChatPin('saved', true, false, false)!.pinned).toBe(true);
});

it('leaves the upstream sidebar action available when the open-chat option is off', async () => {
	expect(openChatPin('saved', false, false, false)).toBeNull();
	const result = { pinned: true, folder_id: null };
	vi.mocked(toggleChatPinnedStatusById).mockResolvedValue(result);
	const onPinChange = vi.fn();
	await toggleChatPin('saved', onPinChange);
	expect(getChatPinnedStatusById).not.toHaveBeenCalled();
	expect(toggleChatPinnedStatusById).toHaveBeenCalledTimes(1);
	expect(movePin).toHaveBeenCalledWith('session', 'saved');
	expect(onPinChange).toHaveBeenCalledWith(result);
	expect(refreshSidebar).not.toHaveBeenCalled();
});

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
