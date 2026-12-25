<script lang="ts">
	import { clock, elapsed } from '$lib/stores/sidebarActivity';

	export let started: number;
</script>

<span class="tabular-nums" dir="ltr">{elapsed(started, $clock)}</span>
