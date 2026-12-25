import { WEBUI_API_BASE_URL } from '$lib/constants';
import { isSavedChatId } from '$lib/utils/chatId';

export type ServerQueue = {
	chatId: string;
	parentId: string;
	ids: string[];
	running: boolean;
	paused: boolean;
};

// backendQueue is already ordered and excludes internal messages. A locally staged
// send has no server position yet: never submit a partial snapshot in its place.
export function serverQueue({
	enabled,
	chatId,
	chat,
	userId,
	reply,
	pending
}: {
	enabled: boolean;
	chatId: string;
	chat: { id: string; user_id: string } | null;
	userId?: string;
	reply?: {
		id: string;
		user_id?: string;
		role: string;
		done?: boolean;
		meta?: { queue_paused?: boolean };
	};
	pending: { id: string; user_id?: string; parentId: string; meta: { queue_position?: number } }[];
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
		pending.some(
			(m) =>
				m.parentId !== reply.id ||
				(m.user_id ?? userId) !== userId ||
				!Number.isInteger(m.meta.queue_position)
		)
	)
		return null;

	const paused = reply.meta?.queue_paused === true;
	const running = reply.done === false;
	if (!running && !paused && !pending.length) return null;
	return { chatId, parentId: reply.id, ids: pending.map((m) => m.id), running, paused };
}

export type QueueChange =
	| { action: 'pause' | 'resume' | 'clear' | 'stop-pause' }
	| { action: 'move'; id: string; to: number }
	| { action: 'edit'; message_id: string; expected_content: string; content: string };

export type QueueUpdate = (queue: ServerQueue, change: QueueChange) => Promise<boolean>;

export async function updateQueue(
	queue: ServerQueue,
	change: QueueChange,
	api: {
		token: string;
		current: () => ServerQueue | null;
		stop: (processQueue: boolean, messageId: string) => Promise<void>;
		reload: () => Promise<unknown>;
		error: (message: string) => void;
	}
) {
	const { chatId, parentId, ids } = queue;
	const sameReply = () => {
		const current = api.current();
		return current?.chatId === chatId && current.parentId === parentId ? current : null;
	};
	const current = sameReply();
	if (!current) return false;
	const stale = 'The queue changed. Review the latest messages and try again.';
	if (ids.length !== current.ids.length || ids.some((id, i) => id !== current.ids[i])) {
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
		operation = change.action === 'stop-pause' ? { action: 'pause' } : change;
	}

	try {
		const response = await fetch(
			`${WEBUI_API_BASE_URL}/chats/${encodeURIComponent(chatId)}/queue`,
			{
				method: 'POST',
				headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${api.token}` },
				body: JSON.stringify({ parent_id: parentId, ids, ...operation })
			}
		);
		const result = await response.json().catch(() => null);
		const latest = sameReply();
		if (!latest) return false;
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
		// Never cancel first: completion could otherwise start the next turn.
		if (change.action === 'stop-pause' && latest.running) {
			if (result?.paused !== true) throw new Error('Queue pause was not confirmed.');
			await api.stop(false, parentId);
		}
		if (sameReply()) await api.reload();
		return true;
	} catch (error) {
		if (sameReply()) api.error(String(error));
		return false;
	}
}
