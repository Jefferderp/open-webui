// Upstream swaps Stop for Send as soon as there's a draft. Keep both available
// when Escape is disabled, so there's still a way to stop without losing input.
export function generationControls(canStop: boolean, hasDraft: boolean, ignoreEscape = true) {
	return {
		stop: canStop && (!hasDraft || ignoreEscape !== false),
		send: !canStop || hasDraft
	};
}
