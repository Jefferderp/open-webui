type Draft = { prompt: string; files: any[] };
type Versioned = Draft & { version: number };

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
	warn: (error: unknown) => void
) {
	let version = 0;
	let initialRead: Promise<void> | undefined;
	let current = snapshot('', []);
	let localFiles = false;
	let pending: Draft | null = null;
	let writing = false;
	let notified = 0;
	let closed = false;
	let timer: ReturnType<typeof setTimeout>;

	async function flush(): Promise<void> {
		clearTimeout(timer);
		if (writing) return;
		writing = true;
		try {
			if (pending && !version && initialRead) await initialRead;
			while (pending) {
				const draft = pending;
				version = (await request({ version, ...draft })).version;
				if (pending === draft) pending = null;
			}
		} catch (error) {
			if (error === 409 || error === 403) {
				closed = true;
				pending = null;
			}
			warn(error);
		} finally {
			writing = false;
		}
		if (!pending && notified > version) await refresh();
	}

	async function refresh(): Promise<void> {
		if (closed || writing || localFiles) return;
		if (pending) return flush();
		if (!initialRead && !version) return (initialRead = read(true));
		return read(false);
	}

	async function read(initial: boolean): Promise<void> {
		try {
			const remote = await request();
			if (remote.version <= version) return;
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
			if (!closed) warn(error);
		}
	}

	return {
		refresh,
		changed(revision: number) {
			notified = Math.max(notified, revision);
			if (revision > version) return refresh();
		},
		flush,
		change(prompt: string, files: any[]) {
			if (closed) return;
			const next = snapshot(prompt, files);
			localFiles = next.files.length !== files.length;
			if (JSON.stringify(next) === JSON.stringify(current)) return;
			current = pending = next;
			clearTimeout(timer);
			timer = setTimeout(flush, 500);
		},
		clear() {
			if (closed) return;
			current = pending = snapshot('', []);
			localFiles = false;
			return flush();
		},
		close(save: boolean) {
			clearTimeout(timer);
			if (!closed && save) void flush();
			else pending = null;
			closed = true;
		}
	};
}
