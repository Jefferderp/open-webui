<script lang="ts">
	import { tick } from 'svelte';
	import { settings } from '$lib/stores';
	import Switch from '$lib/components/common/Switch.svelte';

	export let saveSettings: (patch: Record<string, unknown>) => Promise<void>;
	const options = [
		[
			'classicNavigation',
			'Classic navigation',
			'Open chats and pages directly instead of in workspace tabs.'
		],
		[
			'turnNavigation',
			'Navigate assistant replies',
			'Use floating arrows to jump between the starts of replies instead of scrolling to the bottom.'
		],
		[
			'sidebarControls',
			'Chat controls in the right sidebar',
			'Use the sliders in the chat header for the system prompt, temperature and other chat settings instead of the composer pop-up.'
		],
		[
			'chatPin',
			'Pin from the chat menu',
			'Pin or unpin the current chat without opening the sidebar.'
		],
		[
			'ignoreEscape',
			'Ignore Escape while generating',
			'Keep Stop available while typing. Escape still closes dialogs and can clear tool selections.'
		],
		[
			'twoStageTitles',
			'Two-stage chat titles',
			'Generate a title from the first prompt, then refine it after the reply. Requires automatic titles and uses an extra model call.'
		],
		[
			'enhancedQueue',
			'Sequential queue and controls',
			'Send one message per turn in saved personal chats. Finish or clear queues before switching off. Existing saved items are held until you turn this back on and resume. New messages use upstream batching.'
		],
		[
			'serverDrafts',
			'Sync unsent drafts',
			'Save text and completed uploads to this server before you send, except in temporary chats. Turning this off does not delete saved drafts.'
		],
		[
			'sidebarActivity',
			'Live sidebar activity',
			'Show elapsed time, queue counts, failed and unread replies, and an active chats filter.'
		]
	];
	let saving = false;
	let revision = 0;
	let status = '';

	async function toggle(key: string, value: boolean) {
		if (saving) return;
		const id = `fork-${key}-control`;
		const focused = document.activeElement?.id === id;
		saving = true;
		status = 'Saving…';
		try {
			await saveSettings({ fork: { [key]: value } });
			status = 'Saved';
		} catch {
			// The modal reports save errors. Reset the switch to the last confirmed value.
			status = 'Change not saved. Check your connection and try again.';
			revision++;
		} finally {
			saving = false;
			await tick();
			// Disabling a focused switch drops keyboard focus in Chromium.
			if (focused && document.activeElement === document.body) {
				document.getElementById(id)?.focus({ preventScroll: true });
			}
		}
	}
</script>

<section id="tab-fork" aria-label="Fork Settings" class="space-y-2 text-sm">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<h2 class="font-medium text-lg">Fork Settings</h2>
		<span role="status" class="text-xs">{status}</span>
	</div>
	<p class="text-base-500">
		These account settings save automatically. Turn a feature off to use Open WebUI’s original
		behavior. Reload other windows after changes.
	</p>
	{#key revision}
		{#each options as [key, label, detail]}
			<div class="flex items-center justify-between gap-4 py-2">
				<div>
					<label class="font-medium cursor-pointer" id="fork-{key}" for="fork-{key}-control">
						{label}
					</label>
					<p class="text-xs text-base-500 mt-1">{detail}</p>
				</div>
				<Switch
					ariaLabelledbyId="fork-{key}"
					disabled={saving}
					state={$settings?.fork?.[key] !== false}
					on:change={(event) => toggle(key, event.detail)}
				/>
			</div>
		{/each}
	{/key}
</section>
