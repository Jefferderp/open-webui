type Draft = { prompt: string; files: any[] };
type Versioned = Draft & { version: number };

type Recovery = {
	claim?: () => void;
	local?: string;
	saved?: string;
	off?: string;
	save: (text: string) => void;
	savePair?: (text: string, saved: string, extra?: string) => void;
	restoreCleared?: () => void;
	review?: (remote: Versioned | null, local: string, saved?: string, off?: string) => void;
	discard?: () => void;
};

// Never adopt an unscoped legacy input: we cannot tell who wrote it. Keep
// recovery separate from ordinary OFF-mode restore, even in the same tab.
export const scopedInputKey = (owner: string, key: string) => `${key}:${encodeURIComponent(owner)}`;

// An older PUT may settle after the next editor reads exactly the same text.
// Compare editor identity as well as storage contents in that case.
const recoveryOwners = new WeakMap<Storage, Map<string, symbol>>();

export function draftStorage(
	owner: string,
	key: string,
	storage: Storage = sessionStorage,
	livePrompt?: string
) {
	const inputKey = scopedInputKey(owner, key);
	const recoveryKey = `draft-recovery:${inputKey}`;
	const savedKey = `draft-recovery-saved:${inputKey}`;
	const extraKey = `draft-recovery-extra:${inputKey}`;
	const owners = recoveryOwners.get(storage) ?? new Map<string, symbol>();
	recoveryOwners.set(storage, owners);
	const ownerToken = Symbol();
	let claimed = false;
	// Only a live OFF → ON transition supplies a prompt. An explicit empty
	// string supersedes a stale OFF debounce; undefined is a fresh mount.
	let local = livePrompt;
	let offText: string | undefined;
	let saved: string | undefined;
	// A navigation flush can settle after reopening the same composer. A late
	// success must not clear its replacement's recovery, nor a failure replace it.
	let observed: string | null;
	let observedSaved: string | null;
	let observedInput: string | null;
	let observedExtra: string | null;
	const unchanged = () =>
		(!claimed || owners.get(inputKey) === ownerToken) &&
		storage.getItem(recoveryKey) === observed &&
		storage.getItem(savedKey) === observedSaved &&
		storage.getItem(extraKey) === observedExtra;
	function save(text: string, previous?: string, extra?: string) {
		try {
			if (!unchanged()) return;
			// Write the unseen copy first, before replacing the primary recovery.
			if (extra !== undefined) {
				storage.setItem(extraKey, extra);
				observedExtra = extra;
			}
			if (previous !== undefined) {
				storage.setItem(savedKey, previous);
				observedSaved = previous;
			}
			// Removing an empty recovery would expose the stale OFF input again.
			storage.setItem(recoveryKey, text);
			observed = text;
		} catch {
			// Keep the in-memory choices even when storage is full.
		}
	}
	try {
		const recovered = observed = storage.getItem(recoveryKey);
		observedSaved = storage.getItem(savedKey);
		observedInput = storage.getItem(inputKey);
		observedExtra = storage.getItem(extraKey);
		offText = observedExtra ?? undefined;
		saved = observedSaved ?? undefined;
		if (livePrompt !== undefined) {
			// The live editor supersedes the OFF debounce, not a separate
			// unresolved recovery. Store every distinct choice before replacing it.
			if (recovered !== null && recovered !== livePrompt && recovered !== saved) {
				if (saved === undefined || saved === livePrompt) saved = recovered;
				else {
					storage.setItem(extraKey, recovered);
					observedExtra = offText = recovered;
				}
			}
			save(livePrompt, saved);
			if (observed === livePrompt && observedInput !== null) {
				storage.removeItem(inputKey);
				observedInput = null;
			}
		} else {
			if (recovered !== null) local = recovered;
			const off = JSON.parse(observedInput ?? 'null')?.prompt;
			if (typeof off === 'string' && off !== local) {
				if (local === undefined) local = off;
				else if (saved === undefined) saved = off;
				else if (off !== saved) offText = off;
			}
		}
	} catch {
		// Invalid local JSON must not prevent the server read.
	}
	return {
		inputKey,
		claim() {
			claimed = true;
			owners.set(inputKey, ownerToken);
		},
		off: offText,
		local,
		saved,
		save,
		savePair: save,
		restoreCleared() {
			// Auth teardown can clear the tab before the editor unmounts. Only
			// the most recent editor can reclaim a completely empty namespace.
			try {
				if (owners.get(inputKey) !== ownerToken) return;
				if ([inputKey, recoveryKey, savedKey, extraKey].every(k => storage.getItem(k) === null)) {
					observed = observedSaved = observedExtra = observedInput = null;
				}
			} catch {
				// Storage is unavailable.
			}
		},
		discard() {
			try {
				if (!unchanged()) return;
				storage.removeItem(recoveryKey);
				storage.removeItem(savedKey);
				storage.removeItem(extraKey);
				observedExtra = null;
				// The user may have switched sync off again while a PUT was in flight.
				if (storage.getItem(inputKey) === observedInput) {
					storage.removeItem(inputKey);
					observedInput = null;
				}
				observed = observedSaved = null;
			} catch {
				// Browser storage may be blocked. The server choice still applies.
			}
		}
	};
}

export function draftKey(scope: {
	enabled: boolean;
	owner?: string;
	loading: boolean;
	embedded: boolean;
	temporary: boolean;
	id: string;
	href: string;
	chat: { id: string; user_id: string } | null;
}) {
	const { owner, id, chat } = scope;
	if (!scope.enabled || !owner || scope.loading || scope.temporary || scope.embedded) return null;
	if (!id) return /^\/(?:[?#]|$)/.test(scope.href) ? 'new' : null;
	return chat?.id === id && chat.user_id === owner && id !== 'new' ? id : null;
}

// Never serialize the editor's File objects, inline images, extracted text or machine paths.
function snapshot(prompt: string, files: any[]): Draft {
	return {
		prompt,
		files: files
			.filter((f) => f.type === 'file' && f.status === 'uploaded' && f.id && !f.upload)
			.map(({ id, context }) => (context === 'full' ? { id, context } : { id }))
	};
}

// One instance per open composer. Never rebase a pending edit on a later refresh.
export function draftSync(
	request: (body?: Versioned) => Promise<Versioned>,
	apply: (draft: Draft) => void,
	warn: (error: unknown, unsavedText?: string) => void,
	enabled: () => boolean = () => true,
	recovery?: Recovery
) {
	recovery?.claim?.();
	let local = recovery?.local;
	let editor: string | undefined;
	let saved = recovery?.saved;
	let off = recovery?.off;
	let edited = false;
	let reviewed: Versioned | undefined;
	let resolving = false;
	let version = 0;
	let initialRead: Promise<void> | undefined;
	let current = snapshot('', []);
	let localFiles = false;
	let pending: Draft | null = null;
	let writing = false;
	let notified = 0;
	let closed = false;
	// A 409 stops writes, but this editor can still be used to finish composing.
	let conflictText: string | undefined;
	let detached = false;
	let timer: ReturnType<typeof setTimeout>;

	function showReview(remote: Versioned, text: string) {
		const alternative = saved !== text && saved !== remote.prompt ? saved : undefined;
		if (off !== undefined && off !== text && off !== remote.prompt) {
			recovery?.review?.(remote, text, alternative, off);
		} else recovery?.review?.(remote, text, alternative);
	}

	function preserveText(text: string) {
		if (saved !== undefined) recovery?.savePair?.(text, saved, off);
		else recovery?.save(text);
	}

	function pause() {
		conflictText = pending?.prompt ?? local ?? conflictText ?? '';
		if (pending || local !== undefined || saved !== undefined) preserveText(conflictText);
		stop();
	}

	function stop() {
		clearTimeout(timer);
		closed = true;
		pending = null;
	}

	async function flush(): Promise<void> {
		clearTimeout(timer);
		if (writing) return;
		writing = true;
		try {
			if (pending && !version && initialRead) await initialRead;
			while (pending) {
				// A navigation flush can outlive this editor's settings subscription.
				if (!enabled()) return pause();
				const draft = pending;
				try {
					version = (await request({ version, ...draft })).version;
				} catch (error) {
					// A rejected upload or oversized edit didn't commit. Drain a newer
					// snapshot (especially a clear) against the same revision.
					if (pending !== draft && (error === 422 || error === 413)) continue;
					throw error;
				}
				if (pending === draft) {
					pending = null;
					if (resolving || detached) recovery?.discard?.();
					resolving = false;
				}
			}
		} catch (error) {
			const unsaved = pending?.prompt;
			// A detached composer can no longer retry on focus or reconnect.
			if (detached || resolving || error === 409 || error === 403 || error === 401) pause();
			if (enabled()) warn(error, unsaved);
		} finally {
			writing = false;
		}
		if (!pending && notified > version) await refresh();
	}

	async function refresh(): Promise<void> {
		if (closed || writing || localFiles || reviewed || !enabled()) return;
		if (pending) return flush();
		if (!initialRead && !version) return (initialRead = read(true));
		return read(false);
	}

	async function read(initial: boolean): Promise<void> {
		try {
			const remote = await request();
			if (!enabled() || reviewed) return;
			if (local !== undefined) {
				if (closed) return;
				// Freeze the version shown to the user. A competing write after
				// review must fail CAS, not silently become our new base.
				const distinctSaved = (saved !== undefined && saved !== local) ||
					(off !== undefined && off !== local);
				if (edited || distinctSaved || remote.prompt !== local || remote.files.length) {
					reviewed = remote;
					showReview(remote, local);
					return;
				}
				local = saved = undefined;
				recovery?.discard?.();
			}
			if (remote.version < version) return;
			// GET resolves live file records. Deletion can shrink the returned
			// list without changing the revision; never re-add from a late GET.
			if (remote.version === version && remote.files.length >= current.files.length) return;
			if (pending || localFiles) {
				// An empty initial revision matches the blank editor we started from.
				// Keep the user's typing; CAS still rejects any intervening write.
				if (initial && !version && !notified && !remote.prompt && !remote.files.length) {
					version = remote.version;
				}
				return;
			}
			if (closed) return;
			version = remote.version;
			current = snapshot(remote.prompt, remote.files);
			apply(remote);
		} catch (error) {
			// Another GET already supplied the review snapshot. Its version
			// still guards the resolving PUT; a late failure must not lock the UI.
			if (reviewed) return;
			// An opt-out or account switch can race typing during the initial GET.
			const active = !closed;
			if (error === 403 || error === 401) {
				// A reopened editor may already have newer recovery text. Cancel
				// this reader's navigation flush without re-saving its old copy.
				if (!active) {
					if (pending) preserveText(pending.prompt);
					return stop();
				}
				pause();
			}
			if (active && enabled()) warn(error, conflictText);
		}
	}

	return {
		refresh,
		changed(revision: number) {
			notified = Math.max(notified, revision);
			if (revision > version) return refresh();
		},
		flush,
		resolve(choice: 'local' | 'server' | 'saved' | 'off') {
			if (!reviewed || local === undefined || closed || !enabled()) return;
			const text = choice === 'off' ? off : choice === 'saved' ? saved : local;
			if (text === undefined) return;
			const remote = reviewed;
			version = remote.version;
			const next = choice === 'server' ? remote : snapshot(text, []);
			local = reviewed = saved = undefined;
			recovery?.review?.(null, text);
			current = snapshot(next.prompt, next.files);
			apply(next);
			if (choice === 'server') {
				recovery?.discard?.();
				if (notified > version) return refresh();
				return;
			}
			resolving = true;
			pending = current;
			return flush();
		},
		recoveryText: () => conflictText,
		change(prompt: string, files: any[]) {
			if (detached || !enabled()) return;
			if (local !== undefined) {
				// A blank mount isn't a deletion. Text typed into that blank editor
				// is independent of the unseen browser copy; keep both for review.
				if (!edited && prompt !== local && prompt !== (editor ?? '')) {
					if (saved === undefined) saved = local;
					else if (saved !== local) off ??= local;
				}
				const changed = prompt !== (editor ?? '');
				editor = prompt;
				if (files.length) edited = true;
				if (!changed || prompt === local) return;
				edited = true;
				local = prompt;
				if (conflictText !== undefined) conflictText = prompt;
				preserveText(prompt);
				if (reviewed) showReview(reviewed, local);
				return;
			}
			if (conflictText !== undefined && conflictText !== prompt) {
				conflictText = prompt;
				recovery?.save(prompt);
			}
			if (closed) return;
			const next = snapshot(prompt, files);
			const blocked = localFiles;
			localFiles = next.files.length !== files.length;
			if (JSON.stringify(next) === JSON.stringify(current)) {
				// A local attachment may have suppressed the initial restore or a clear.
				if (blocked && !localFiles && !pending) return refresh();
				return;
			}
			current = pending = next;
			clearTimeout(timer);
			timer = setTimeout(flush, 500);
		},
		clear() {
			if (local !== undefined || !enabled()) return;
			if (!detached && conflictText) {
				conflictText = '';
				recovery?.save('');
			}
			if (closed) return;
			current = pending = snapshot('', []);
			localFiles = false;
			return flush();
		},
		close(save: boolean, preserve = !enabled()) {
			detached = true;
			clearTimeout(timer);
			// The fetch interceptor can sign out, clear sessionStorage and
			// destroy the composer *before* returning a 401 to read/flush.
			const unsaved = pending?.prompt ?? local ?? conflictText;
			if (preserve && unsaved !== undefined) recovery?.restoreCleared?.();
			// Checkpoint before leaving, not when the request settles. A reopened
			// editor must see this pending edit (including an intentional clear).
			// Successful writes remove only their own unchanged checkpoint.
			if (pending && (save || preserve)) preserveText(pending.prompt);
			else if (preserve && unsaved !== undefined) preserveText(unsaved);
			if (!closed && save) void flush();
			else pending = null;
			closed = true;
		}
	};
}
