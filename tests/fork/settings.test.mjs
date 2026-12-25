import { afterEach, expect, test, vi } from 'vitest';
import { updateUserSettings } from '../../src/lib/apis/users/index.ts';

vi.mock('$lib/apis/auths/reauth', () => ({}));
vi.mock('$lib/constants', () => ({ WEBUI_API_BASE_URL: '/api/v1' }));
vi.mock('$lib/utils', () => ({}));

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const patch = { ui: { fork: { serverDrafts: false } } };

test.each([
	['offline', () => Promise.reject(new TypeError('Offline'))],
	['unreadable response', () => new Response('not JSON', { status: 503 })],
	['empty acknowledgement', () => Response.json(null)],
	['missing switch', () => Response.json({ ui: {} })],
	['wrong value', () => Response.json({ ui: { fork: { serverDrafts: true } } })]
])('a failed preference save must not look successful: %s', async (_, response) => {
	vi.spyOn(console, 'error').mockImplementation(() => {});
	vi.stubGlobal('fetch', vi.fn().mockImplementation(async () => response()));
	await expect(updateUserSettings('', patch)).rejects.toBeTruthy();
});

test('only posts the changed switch and accepts the full confirmed settings', async () => {
	const saved = { ui: { fork: { chatPin: false, serverDrafts: false } } };
	const fetch = vi.fn().mockResolvedValue(Response.json(saved));
	vi.stubGlobal('fetch', fetch);
	await expect(updateUserSettings('', patch)).resolves.toEqual(saved);
	expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual(patch);
});
