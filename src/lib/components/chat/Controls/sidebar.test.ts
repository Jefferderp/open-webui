import { describe, expect, it } from 'vitest';
import { controlsLocation, dockControls } from './sidebar';

describe('per-chat controls', () => {
	it('defaults to the header, including workspace chat tabs', () => {
		expect(controlsLocation(undefined, true, false, false)).toBe('sidebar');
		expect(controlsLocation(true, true, true, true)).toBe('sidebar');
	});

	it('preserves upstream for opt-outs and composers without a chat header', () => {
		expect(controlsLocation(false, true, false, false)).toBe('composer');
		expect(controlsLocation(false, true, true, true)).toBe('composer');
		expect(controlsLocation(true, true, true, false)).toBe('composer');
	});

	it('never offers the sidebar without access', () => {
		expect(controlsLocation(true, false, false, false)).toBe('hidden');
	});

	it('uses the actual pane width, not just the viewport, when docking', () => {
		expect(dockControls(0, false)).toBe(false);
		expect(dockControls(560, false)).toBe(false);
		expect(dockControls(1100, true)).toBe(false);
		expect(dockControls(1100, false)).toBe(true);
	});
});
