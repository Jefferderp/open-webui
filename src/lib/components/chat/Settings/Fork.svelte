<script lang="ts">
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
			'chatPin',
			'Pin from the chat menu',
			'Pin or unpin the current chat without opening the sidebar.'
		],
		[
			'ignoreEscape',
			'Ignore Escape while generating',
			'Use Stop to cancel a reply. Escape still closes dialogs.'
		],
		[
			'twoStageTitles',
			'Update the first title twice',
			'Generate a title from the first prompt, then refine it after the reply. Requires automatic titles and uses an extra model call.'
		],
		[
			'enhancedQueue',
			'Sequential queue and controls',
			'Send one message per turn. Reorder, edit, clear or pause saved personal queues. Off restores upstream batching and steering.'
		],
		[
			'serverDrafts',
			'Sync unsent drafts',
			'Store unsent text and uploaded attachments on this server across devices. Excludes temporary chats.'
		],
		[
			'sidebarActivity',
			'Live sidebar activity',
			'Show elapsed time, queue counts, failed and unread replies, and an active chats filter.'
		]
	];
	let saving = false;
	let revision = 0;

	async function toggle(key: string, value: boolean) {
		saving = true;
		try {
			await saveSettings({ fork: { [key]: value } });
		} catch {
			// The modal reports save errors. Reset the switch to the last confirmed value.
			revision++;
		} finally {
			saving = false;
		}
	}
</script>

<section id="tab-fork" aria-label="Fork Settings" class="space-y-2 text-sm">
	<h2 class="font-medium text-lg">Fork Settings</h2>
	<p class="text-base-500">
		These account settings save automatically. Turn a feature off to use Open WebUI’s original
		behavior. Reload other windows after changes.
	</p>
	{#key revision}
		{#each options as [key, label, detail]}
			<div class="flex items-center justify-between gap-4 py-2">
				<div>
					<div class="font-medium" id="fork-{key}">{label}</div>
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
