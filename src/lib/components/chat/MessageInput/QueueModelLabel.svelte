<script lang="ts">
	import { getContext } from 'svelte';

	const i18n = getContext<any>('i18n');
	export let label: string | null | undefined;
</script>

{#if label !== undefined}
	<div class="px-2 pt-1 text-xs text-base-600 dark:text-base-300 break-words">
		{$i18n.t('Model')}: <bdi class="font-medium">{label ?? $i18n.t('Unknown')}</bdi>
	</div>
{/if}
