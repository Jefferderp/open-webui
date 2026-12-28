import { WEBUI_API_BASE_URL } from '$lib/constants';
import { isSavedChatId } from '$lib/utils/chatId';

function queueRevision(value: unknown): number {
	return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : 0;
}

// A token can land while loadChat is fetching another client's queue change.
// Keep the live text, but use the fetched links and pause state. Preserve children
// added locally since the fetch began, not older links removed by the server.
type QueueMeta = { queue_paused?: boolean; queue_revision?: unknown; queue_cancelled?: boolean };
type Reply = { childrenIds?: string[]; meta?: QueueMeta & Record<string, unknown> };
export function mergeLiveReply<T extends Reply, U extends Reply>(
	loaded: T,
	live: U,
	previous: string[] = []
) {
	const added = (live.childrenIds ?? []).filter((id) => !previous.includes(id));
	return {
		...loaded,
		...live,
		childrenIds: [...new Set([...(loaded.childrenIds ?? []), ...added])],
		meta: {
			...loaded.meta, ...live.meta,
			queue_paused: loaded.meta?.queue_paused,
			queue_revision: queueRevision(loaded.meta?.queue_revision)
		}
	};
}

export type ServerQueue = {
	chatId: string;
	parentId: string;
	ids: string[];
	revision: number;
	confirmed: boolean;
	running: boolean;
	paused: boolean;
	cancelled?: boolean;
};

type QueueSnapshot = Pick<ServerQueue, 'chatId' | 'parentId' | 'confirmed' | 'ids'> & {
	acknowledged?: boolean;
	revision?: number;
	paused?: boolean;
};

// A claimed pending row is replaced with a new user ID. A union of the two
// histories would retain the placeholder and misidentify the claim as an edit.
export function reconcileQueueRefresh(
	before: QueueSnapshot | null,
	current: QueueSnapshot | null,
	fresh: { currentId?: string; messages?: Record<string, { parentId?: string; done?: boolean; meta?: QueueMeta }> }
) {
	if (
		!before || !current ||
		(!before.confirmed && !before.acknowledged) || (!current.confirmed && !current.acknowledged) ||
		before.paused !== current.paused ||
		before.revision !== current.revision ||
		before.chatId !== current.chatId || before.parentId !== current.parentId ||
		before.ids.length !== current.ids.length || before.ids.some((id, i) => id !== current.ids[i])
	) return false;
	const messages = fresh?.messages;
	const parent = messages?.[before.parentId];
	if (!messages || !parent) return false;
	// A remote pause can arrive before the first enqueue. A changed pause or
	// a removed placeholder cannot be reconciled by a union of child IDs.
	if (fresh.currentId === before.parentId) {
		return queueRevision(parent.meta?.queue_revision) > (before.revision ?? 0) ||
			Boolean(parent.meta?.queue_paused) !== Boolean(before.paused) ||
			before.ids.some((id) => !messages[id]);
	}
	if (!parent.done || !before.ids.length) return false;
	const seen = new Set<string>();
	let id = fresh.currentId;
	while (id && !seen.has(id)) {
		if (id === before.parentId) return true;
		seen.add(id);
		id = messages[id]?.parentId;
	}
	return false;
}

// backendQueue is already ordered and excludes internal messages. A locally staged
// send has no server position yet: never submit a partial snapshot in its place.
export function serverQueue({
	enabled,
	chatId,
	chat,
	userId,
	reply,
	pending,
	saved
}: {
	enabled: boolean;
	chatId: string;
	chat: { id: string; user_id: string } | null;
	userId?: string;
	saved?: WeakSet<object>;
	reply?: {
		id: string;
		user_id?: string;
		role: string;
		done?: boolean;
		meta?: QueueMeta;
	};
	pending: {
		id: string;
		user_id?: string;
		parentId: string;
		meta: { queue_position?: number };
	}[];
}): ServerQueue | null {
	if (
		!enabled ||
		!isSavedChatId(chatId) ||
		chat?.id !== chatId ||
		!userId ||
		chat.user_id !== userId ||
		!reply?.id ||
		reply.role !== 'assistant' ||
		(reply.user_id ?? userId) !== userId ||
		pending.some((m) => m.parentId !== reply.id || (m.user_id ?? userId) !== userId)
	)
		return null;

	const paused = reply.meta?.queue_paused === true;
	const running = reply.done === false;
	if (!running && !paused && !pending.length) return null;
	const revision = queueRevision(reply.meta?.queue_revision);
	// Keep every row in the keyed editor, but only trust a missing position for
	// legacy rows loaded from the server.
	const confirmed = pending.every(
		({ meta }) =>
			Number.isInteger(meta.queue_position) || (meta.queue_position == null && saved?.has(meta))
	);
	const ids = pending.map((m) => m.id);
	return { chatId, parentId: reply.id, ids, revision, confirmed, running, paused,
		cancelled: reply.meta?.queue_cancelled };
}

export type QueueChange =
	| { action: 'pause' | 'resume' | 'clear' }
	| { action: 'move'; id: string; to: number }
	| { action: 'remove'; message_id: string }
	| { action: 'edit'; message_id: string; expected_content: string; content: string };

export type QueueUpdate = (queue: ServerQueue, change: QueueChange) => Promise<boolean>;

export async function updateQueue(
	queue: ServerQueue,
	change: QueueChange,
	api: {
		token: string;
		current: () => ServerQueue | null;
		reload: () => Promise<unknown>;
		error: (message: string) => void;
	}
) {
	const { chatId, parentId, ids } = queue;
	const sameReply = () => {
		const current = api.current();
		return current?.confirmed && current.chatId === chatId && current.parentId === parentId
			? current
			: null;
	};
	const current = sameReply();
	if (!queue.confirmed || !current) return false;
	const stale = 'The queue changed. Review the latest messages and try again.';
	if (
		(change.action === 'resume' && queue.running !== current.running) ||
		queue.revision !== current.revision ||
		ids.length !== current.ids.length || ids.some((id, i) => id !== current.ids[i])
	) {
		api.error(stale);
		return false;
	}

	let operation;
	if (change.action === 'move') {
		const from = ids.indexOf(change.id);
		if (from < 0 || change.to < 0 || change.to >= ids.length || from === change.to) return false;
		const order = [...ids];
		order.splice(from, 1);
		order.splice(change.to, 0, change.id);
		operation = { action: 'reorder', order };
	} else {
		operation = change;
	}

	try {
		const response = await fetch(
			`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/queue`,
			{
				method: 'POST',
				headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${api.token}` },
				body: JSON.stringify({
					parent_id: parentId,
					ids,
					expected_revision: queue.revision,
					expected_done: change.action === 'resume' ? !queue.running : undefined,
					require_paused: change.action === 'edit' && queue.paused ? true : undefined,
					...operation
				})
			}
		);
		const result = await response.json().catch(() => null);
		if (!sameReply()) return false;
		if (!response.ok) {
			if (response.status === 409) {
				api.error(stale);
				await api.reload();
			} else
				api.error(
					typeof result?.detail === 'string' ? result.detail : 'Could not update the queue.'
				);
			return false;
		}
		if (change.action === 'resume' && result?.paused === true) {
			api.error('Resolve the pending approval before resuming the queue.');
			await api.reload();
			return false;
		}
		if (change.action === 'pause' && result?.paused !== true) {
			throw new Error('Queue pause was not confirmed.');
		}
		await api.reload();
		return true;
	} catch (error) {
		if (sameReply()) api.error(String(error));
		return false;
	}
}
