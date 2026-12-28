import { expect, test } from 'vitest';
import { draftStorage } from './drafts';

test('checkpointing a clear only writes the changed copy and keeps both alternatives', () => {
	const data = new Map<string, string>();
	const writes: string[] = [];
	const storage = {
		getItem: (key: string) => data.get(key) ?? null,
		setItem(key: string, value: string) {
			writes.push(value);
			data.set(key, value);
		}
	} as Storage;
	const open = () => draftStorage('owner', 'chat-input', storage);
	const draft = open();
	draft.savePair('current', 'saved', 'off');
	writes.length = 0;
	draft.savePair('', 'saved', 'off');
	draft.savePair('', 'saved', 'off');
	expect(open()).toMatchObject({ local: '', saved: 'saved', off: 'off' });
	expect(writes).toEqual(['']);
});
