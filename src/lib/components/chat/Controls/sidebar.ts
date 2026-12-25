/** Notes and other embedded composers have no chat header. Keep their local controls. */
export function controlsLocation(
	enabled: boolean | undefined,
	allowed: boolean,
	embedded: boolean,
	tabbed: boolean
) {
	if (!allowed) return 'hidden';
	return enabled !== false && (!embedded || tabbed) ? 'sidebar' : 'composer';
}

// Leave room for the composer alongside the minimum panel width, even in a split view.
export const minChatWidth = 420;
export const minControlsWidth = 300;
export const dockControls = (width: number, mobile: boolean) =>
	!mobile && width >= minChatWidth + minControlsWidth + 1;
