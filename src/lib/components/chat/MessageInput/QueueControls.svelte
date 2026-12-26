<script lang="ts">
	import { getContext } from 'svelte';
	import BarsArrowUp from '$lib/components/icons/BarsArrowUp.svelte';
	import ChevronDown from '$lib/components/icons/ChevronDown.svelte';
	import ChevronUp from '$lib/components/icons/ChevronUp.svelte';
	import type { QueueChange, QueueUpdate, ServerQueue } from '../queueControls';
	import QueuedMessageItem from './QueuedMessageItem.svelte';
	import QueueModelLabel from './QueueModelLabel.svelte';
	import type { QueueRow } from '../queueModels';

	const i18n = getContext<any>('i18n');
	export let queue: ServerQueue;
	export let items: QueueRow[];
	export let onUpdate: QueueUpdate;

	let updating = false;
	$: busy = updating || !queue.confirmed;
	let drag: { id: string; snapshot: ServerQueue } | null = null;
	let target = '';
	let edit: { id: string; snapshot: ServerQueue; original: string; content: string } | null = null;
	$: if (edit && !queue.ids.includes(edit.id)) edit = null;
	$: if (drag && !queue.confirmed) endDrag();

	async function apply(change: QueueChange, snapshot = queue) {
		if (updating || !queue.confirmed || !snapshot.confirmed) return;
		updating = true;
		try {
			const saved = await onUpdate(snapshot, change);
			if (edit && change.action === 'edit') {
				// A retry can adopt a new order, never someone else's replacement text.
				if (saved) edit = null;
				else if (queue.confirmed) edit.snapshot = queue;
			}
			return saved;
		} finally {
			updating = false;
		}
	}

	async function beginEdit(id: string) {
		if (busy || edit) return;
		if (!queue.paused && !(await apply({ action: 'pause' }))) return;
		const item = items.find((item) => item.id === id);
		if (!item || !queue.paused || !queue.confirmed) return;
		edit = { id, snapshot: queue, original: item.prompt, content: item.prompt };
	}

	function endDrag() {
		drag = null;
		target = '';
	}
</script>

<div class="flex flex-wrap items-center gap-1 text-xs px-1 py-0.5">
	<span class="me-auto font-medium" aria-live="polite">
		{queue.paused ? $i18n.t('Queue paused') : $i18n.t('Queue')} ({queue.ids.length})
	</span>
	<button
		type="button"
		disabled={busy || (!!edit && queue.paused)}
		on:click={() => apply({ action: queue.paused ? 'resume' : 'pause' })}
	>
		{queue.paused ? $i18n.t('Resume queue') : $i18n.t('Pause queue')}
	</button>
	{#if queue.running}
		<button type="button" disabled={busy} on:click={() => apply({ action: 'stop-pause' })}>
			{$i18n.t('Stop and pause')}
		</button>
	{/if}
	{#if queue.ids.length}
		<button
			type="button"
			disabled={busy || !!edit}
			on:click={() => {
				if (window.confirm($i18n.t('Clear all queued messages?'))) apply({ action: 'clear' });
			}}>{$i18n.t('Clear queue')}</button
		>
	{/if}
</div>

{#if queue.paused && queue.cancelled}
	<p role="status" class="px-1 py-1 text-xs text-amber-700 dark:text-amber-300">
		{$i18n.t('Stop requested. Remote tools may still be running. Check before resuming.')}
	</p>
{/if}

<ol>
	{#each items as item, index (item.id)}
		<li
			class="rounded-xl {target === item.id ? 'bg-base-500/10' : ''}"
			class:cursor-grab={!edit && !busy && items.length > 1}
			draggable={!edit && !busy && items.length > 1}
			on:dragstart={(event) => {
				if (!event.dataTransfer || edit || busy) return;
				event.dataTransfer.effectAllowed = 'move';
				event.dataTransfer.setData('application/x-queue-item', item.id);
				drag = { id: item.id, snapshot: queue };
			}}
			on:dragover={(event) => {
				if (!drag) return;
				event.preventDefault();
				target = item.id;
			}}
			on:dragend={endDrag}
			on:drop={(event) => {
				if (!drag) return;
				event.preventDefault();
				apply({ action: 'move', id: drag.id, to: index }, drag.snapshot);
				endDrag();
			}}
		>
			<QueueModelLabel label={item.modelLabel} />
			<div class="flex items-center text-base-500">
				{#if items.length > 1}
					{#each [{ icon: BarsArrowUp, label: $i18n.t('Move to front'), to: 0 }, { icon: ChevronUp, label: $i18n.t('Move up'), to: index - 1 }, { icon: ChevronDown, label: $i18n.t('Move down'), to: index + 1 }] as { icon, label, to }}
						<button
							type="button"
							title={label}
							aria-label={label}
							disabled={busy || !!edit || to === index || to < 0 || to >= items.length}
							on:click={() => apply({ action: 'move', id: item.id, to })}
						>
							<svelte:component this={icon} className="size-4" />
						</button>
					{/each}
				{/if}
				<div class="flex-1 min-w-0" inert={busy || !!edit}>
					<QueuedMessageItem
						id={item.id}
						content={item.prompt}
						files={item.files}
						onDelete={() => apply({ action: 'remove', message_id: item.id })}
						onEdit={() => beginEdit(item.id)}
					/>
				</div>
			</div>
			{#if edit?.id === item.id}
				<div class="p-1 text-xs text-end">
					<p role="status" class="text-start mb-1">
						{item.prompt !== edit.original
							? $i18n.t('Message changed elsewhere. Copy your edits before reopening it.')
							: queue.paused
								? $i18n.t('The queue stays paused until you resume it.')
								: $i18n.t('Queue resumed elsewhere. Pause it to save your edits.')}
					</p>
					<textarea
						aria-label={$i18n.t('Edit queued message')}
						class="w-full rounded-lg bg-base-500/10 p-2 text-sm"
						rows="3"
						disabled={updating}
						bind:value={edit.content}
						on:keydown={(event) => {
							if (event.key === 'Escape' && !updating) {
								event.stopPropagation();
								edit = null;
							}
						}}
					></textarea>
					<button type="button" disabled={updating} on:click={() => (edit = null)}
						>{$i18n.t('Cancel')}</button
					>
					<button
						type="button"
						disabled={busy ||
							!queue.paused ||
							item.prompt !== edit.original ||
							(!edit.content.trim() && !item.files.length)}
						on:click={() =>
							edit &&
							apply(
								{
									action: 'edit',
									message_id: edit.id,
									expected_content: edit.original,
									content: edit.content
								},
								edit.snapshot
							)}>{$i18n.t('Save')}</button
					>
				</div>
			{/if}
		</li>
	{/each}
</ol>

<style>
	button {
		padding: 0.3rem;
		border-radius: 0.5rem;
	}
	button:hover:enabled {
		background: color-mix(in srgb, currentColor 8%, transparent);
	}
	button:disabled {
		opacity: 0.35;
		cursor: not-allowed;
	}
</style>
