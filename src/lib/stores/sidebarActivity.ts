import { readable, writable, type Readable } from 'svelte/store';

type Chat = {
	id: string;
	active?: unknown;
	pending_approval?: unknown;
	updated_at?: number | null;
	last_read_at?: number | null;
};
type Detail = {
	message_id?: string;
	started?: number;
	queued?: number;
	status?: 'failed' | 'interrupted' | 'unfinished' | 'completed' | null;
	unread?: boolean;
};
type Queues = Record<string, unknown[]>;
type State = {
	enabled: boolean;
	only: boolean;
	local: Queues;
	details: Map<string, Detail>;
};
type ChatEvent = {
	chat_id: string;
	message_id?: string;
	data: {
		type: string;
		data?: {
			active?: boolean;
			done?: boolean;
			error?: unknown;
			last_read_at?: number;
			usage?: { incomplete?: boolean };
		};
	};
};

export const sidebarActivityKey = Symbol('sidebarActivity');
export type SidebarActivity = ReturnType<typeof createSidebarActivity>;

// Keep list membership, activity, approvals and read timestamps in the native stores.
// Only fetch the missing details, once per loaded id across all three lists.
export function createSidebarActivity(
	load: (ids: string[], signal: AbortSignal) => Promise<Record<string, Detail>>,
	queues: Readable<Queues>
) {
	const state: State = { enabled: false, only: false, local: {}, details: new Map() };
	const { subscribe, set } = writable(state);
	const lists = new Map<string, Map<string, Chat>>();
	const pending = new Set<string>();
	let account: string | null = null;
	let controller: AbortController | undefined;
	let unsubscribe: (() => void) | undefined;

	async function flush() {
		if (controller || !account || !pending.size) return;
		controller = new AbortController();
		const { signal } = controller;
		while (pending.size && !signal.aborted) {
			const ids = [...pending].slice(0, 200);
			const before = ids.map((id) => state.details.get(id));
			ids.forEach((id) => pending.delete(id));
			try {
				const result = await load(ids, signal);
				if (signal.aborted) return;
				ids.forEach((id, i) => {
					const row = result[id];
					const current = state.details.get(id);
					if (current !== before[i]) {
						// A live terminal event wins, but it doesn't carry the queue count.
						// Only merge that field for the same reply, never across branches.
						if (current?.message_id && current.message_id === row?.message_id) {
							current.queued = row.queued;
						}
						return;
					}
					const unread = row?.message_id === before[i]?.message_id ? before[i]?.unread : undefined;
					state.details.set(id, { ...row, unread });
				});
				set(state);
			} catch {
				// Native indicators still work. Retry on reconnect or the next queue change.
			}
		}
		if (!signal.aborted) controller = undefined;
	}

	function request(id: string) {
		if (!pending.size && !controller) queueMicrotask(flush);
		pending.add(id);
	}

	function configure(userId: string | null) {
		if (account === userId) return;
		account = userId;
		controller?.abort();
		controller = undefined;
		unsubscribe?.();
		pending.clear();
		lists.clear();
		state.details.clear();
		state.only = false;
		state.local = {};
		state.enabled = !!account;
		if (account)
			unsubscribe = queues.subscribe((value) => {
				state.local = value;
				set(state);
			});
		else set(state);
	}

	function watch(key: string, rows: Chat[] | null) {
		if (!account) return;
		const previous = lists.get(key);
		const next = new Map(rows?.map((row) => [row.id, row] as const));
		if (next.size) lists.set(key, next);
		else lists.delete(key);
		for (const [id, chat] of next) {
			const old = previous?.get(id);
			if (!state.details.has(id)) {
				state.details.set(id, {});
				request(id);
			} else if (old) {
				// A native list refresh can be the only evidence of a missed socket event.
				const missedStop = old.active && !chat.active && state.details.get(id)?.status === 'unfinished';
				if (old.updated_at !== chat.updated_at || (!old.active && chat.active) || missedStop) {
					request(id);
				}
				if (old.last_read_at !== chat.last_read_at && typeof chat.last_read_at === 'number') {
					setUnread(id, !chat.last_read_at || (chat.updated_at ?? 0) > chat.last_read_at);
				}
			}
		}
		for (const id of previous?.keys() ?? []) {
			if (!next.has(id) && ![...lists.values()].some((ids) => ids.has(id))) {
				state.details.delete(id);
				pending.delete(id);
			}
		}
	}

	function setUnread(id: string | undefined, unread: boolean) {
		if (!account) return;
		const rows = id ? [state.details.get(id)] : state.details.values();
		let changed = false;
		for (const row of rows) {
			if (row?.status === 'completed' && row.unread !== unread) {
				row.unread = unread;
				changed = true;
			}
		}
		if (changed) set(state);
	}

	function event({ chat_id: id, message_id, data }: ChatEvent) {
		const row = state.details.get(id);
		if (!row || !data) return;
		const payload = data.data;
		// List notifications can identify the prompt, and the last run to stop can
		// belong to a sibling branch. Reconcile at chat scope before gating replies.
		if (data.type === 'chat:list') {
			if (typeof payload?.last_read_at === 'number') return setUnread(id, payload.last_read_at === 0);
			return request(id);
		}
		if (data.type === 'chat:reload' || data.type === 'chat:queue:changed') return request(id);
		if (data.type === 'chat:active' && payload?.active === false) {
			if (!row.status || row.status === 'unfinished' || row.message_id !== message_id) request(id);
			return;
		}
		if (
			data.type !== 'chat:active' &&
			message_id &&
			row.message_id &&
			row.message_id !== message_id
		)
			return;
		if (data.type === 'chat:active' && payload?.active) {
			// A completed row may receive delayed activation from another branch.
			// Reconcile against the database instead of reopening a finished turn.
			if (row.message_id && row.status && row.status !== 'unfinished') return request(id);
			if (row.status === 'unfinished' && row.message_id === message_id) return;
			state.details.set(id, {
				message_id,
				queued: row.queued,
				started: Date.now() / 1000,
				status: 'unfinished'
			});
		} else if (
			data.type === 'chat:message:error' ||
			(data.type === 'chat:completion' && payload?.error)
		) {
			state.details.set(id, { ...row, status: 'failed', unread: false });
		} else if (
			(data.type === 'chat:runs:cancel' ||
				(data.type === 'chat:completion' && payload?.usage?.incomplete)) &&
			row.status !== 'failed'
		) {
			state.details.set(id, { ...row, status: 'interrupted', unread: false });
		} else if (
			data.type === 'chat:completion' &&
			payload?.done &&
			row.status !== 'failed' &&
			row.status !== 'interrupted' &&
			row.status !== 'completed'
		) {
			state.details.set(id, { ...row, status: 'completed', unread: true });
		} else return;
		set(state);
	}

	return {
		subscribe,
		configure,
		watch,
		event,
		read: (id?: string) => setUnread(id, false),
		markUnread: (id: string) => setUnread(id, true),
		refresh: () => state.details.forEach((_, id) => request(id)),
		toggle: () => {
			state.only = state.enabled && !state.only;
			set(state);
		}
	};
}

function queued(state: State, id: string) {
	return (state.local[id]?.length ?? 0) + (state.details.get(id)?.queued ?? 0);
}

export function activityFor(state: State, chat: Chat, unread = false) {
	if (!state.enabled) return null;
	const row = state.details.get(chat.id);
	let status = row?.status ?? null;
	if (chat.active || chat.pending_approval) status = null;
	else if (status === 'unfinished') status = 'interrupted';
	else if (status === 'completed' && !(row?.unread ?? unread)) status = null;
	const started =
		chat.active && !chat.pending_approval && row?.status === 'unfinished' ? row.started : undefined;
	return {
		status,
		queued: queued(state, chat.id),
		started: started && started > 1e10 ? started / 1000 : started
	};
}

const isActive = (state: State, row: Chat) =>
	row.active || row.pending_approval || queued(state, row.id) > 0;
export function filterChats<T extends Chat>(state: State, rows: T[]) {
	return state.only ? rows.filter((row) => isActive(state, row)) : rows;
}
export function filterPins<T extends { type: string; chat?: Chat }>(state: State, rows: T[]) {
	return state.only
		? rows.filter((row) => row.type !== 'chat' || (row.chat && isActive(state, row.chat)))
		: rows;
}

// Only elapsed labels subscribe. No per-row timers and no ticking the lists.
export const clock = readable(0, (set) => {
	const tick = () => set(Date.now() / 1000);
	tick();
	const timer = setInterval(tick, 1000);
	return () => clearInterval(timer);
});
export function elapsed(started: number, now: number) {
	const seconds = Math.max(0, Math.floor(now - started));
	return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}
