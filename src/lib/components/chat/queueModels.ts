// In-memory request inputs only. Never put these on display rows or history messages.
export type QueueSelection = {
	params: Record<string, any>;
	stream: boolean;
	system: string;
	toolIds: string[];
	skillIds: string[];
	filterIds: string[];
	features: {
		image_generation?: boolean | { model: string };
		video_generation?: boolean | { model: string };
		web_search?: boolean;
		code_interpreter?: boolean;
		memory?: boolean;
		voice?: boolean;
	};
	machineId: string | null;
	chatVariables: Record<string, unknown>;
};

export type QueueRow = {
	id: string;
	prompt: string;
	files: any[];
	error?: string;
	modelLabel?: string | null;
};

// Only public model IDs belong in the row. Never stringify arbitrary metadata,
// endpoint URLs or credentials. An unknown target is not the current picker.
export function queueModelLabel(ids: unknown): string | null {
	if (!Array.isArray(ids) || !ids.length) return null;
	for (const id of ids) {
		if (
			typeof id !== 'string' ||
			!/^[-\p{L}\p{N}_.:/+ ]{1,256}$/u.test(id) ||
			!id.trim() ||
			/\/\/|(?:^|[ /:])(?:sk-|bearer |eyJ[\w-]+\.)/i.test(id)
		) return null;
	}
	return ids.join(', ');
}
