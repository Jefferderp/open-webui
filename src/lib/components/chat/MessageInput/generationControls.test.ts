import { describe, expect, test } from 'vitest';
import { generationControls } from './generationControls';

describe('composer while generating', () => {
	for (const ignoreEscape of [undefined, true, false]) {
		test(`ignoreEscape=${ignoreEscape}: keep Stop accessible without sacrificing Send`, () => {
			expect(generationControls(true, false, ignoreEscape)).toEqual({ stop: true, send: false });
			expect(generationControls(true, true, ignoreEscape)).toEqual({
				stop: ignoreEscape !== false,
				send: true
			});
		});
		test(`ignoreEscape=${ignoreEscape}: inactive or not the owner`, () => {
			for (const draft of [false, true]) {
				expect(generationControls(false, draft, ignoreEscape)).toEqual({ stop: false, send: true });
			}
		});
	}
});
