<script lang="ts">
	import { getContext } from 'svelte';
	import { fly } from 'svelte/transition';
	import Drawer from '$lib/components/common/Drawer.svelte';
	import ResizableSidePanel from '$lib/components/common/ResizableSidePanel.svelte';
	import Controls from './Controls.svelte';
	import { minChatWidth, minControlsWidth } from './sidebar';

	const i18n: any = getContext('i18n');
	export let id: string;
	export let docked: boolean;
	export let params: Record<string, any>;
	export let chatFiles: any[];
	export let onParamChange: (key: string, value: unknown) => void;
	export let onClose: () => void;

	// Handle Escape inside the drawer before the global chat shortcuts. Let
	// an editor, IME or nested popup that consumed the key keep it.
	function drawerKey(event: KeyboardEvent) {
		if (docked || event.key !== 'Escape' || event.defaultPrevented || event.isComposing || event.keyCode === 229) return;
		if ((event.target as Element)?.closest('[aria-expanded="true"], [role="listbox"], [role="menu"]')) return;
		event.preventDefault();
		event.stopPropagation();
		onClose();
	}
</script>

{#snippet content()}
	<aside
		{id}
		data-chat-controls
		on:keydown={drawerKey}
		aria-label={$i18n.t('Chat controls')}
		class="relative h-full overflow-y-auto overscroll-contain bg-base-0 px-4 pb-safe-bottom scrollbar-thin dark:bg-base-900"
		in:fly={{ x: 24, duration: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 150 }}
	>
		<Controls bind:chatFiles bind:params {onParamChange} on:close={onClose} />
	</aside>
{/snippet}

{#if docked}
	<ResizableSidePanel
		open
		minWidth={minControlsWidth}
		minSiblingWidth={minChatWidth + 1}
		storageKey="chatControls.sidebar.width"
		resizerId="{id}-resizer"
		className="h-full min-w-0 overflow-hidden max-w-[58%]"
	>
		{@render content()}
	</ResizableSidePanel>
{:else}
	<Drawer
		show
		ariaLabel={$i18n.t('Chat controls')}
		onRequestClose={onClose}
		className="ms-auto h-full max-w-md"
	>
		{@render content()}
	</Drawer>
{/if}
