<script lang="ts">
	import { getContext, onMount } from 'svelte';

	export let messagesContainerId: string;
	export let loadEarlierTurns: () => Promise<boolean> | undefined;
	export let autoScroll: boolean;

	const i18n: any = getContext('i18n');
	let previous = false;
	let next = false;
	let jump: (up: boolean) => void;

	onMount(() => {
		const pane = document.getElementById(messagesContainerId);
		const list = pane?.querySelector<HTMLElement>('[data-turn-list]');
		const section = list?.querySelector('section');
		const tail = list?.querySelector<HTMLElement>('[data-turn-tail]');
		if (!pane || !list || !section || !tail) return;

		// Only mounted branch rows, in reading order. Don't measure every row while streaming.
		const turns = section.getElementsByClassName('assistant-turn');
		const line = () => pane.getBoundingClientRect().top +
			parseFloat(getComputedStyle(list).paddingTop);
		const top = (row: Element) => row.getBoundingClientRect().top;
		const earlier = () => section.dataset.earlier === 'true';
		// Let short replies reach the top. Stay outside the chat's 5px auto-follow threshold.
		const spaceFor = (target: number) =>
			tail.offsetHeight + target + pane.clientHeight + 8 - pane.scrollHeight;
		const refresh = () => {
			// Release the extra space as the answer grows or the reader scrolls back up.
			if (tail.style.height) {
				const needed = spaceFor(pane.scrollTop);
				if (needed < tail.offsetHeight) tail.style.height = needed > 0 ? `${needed}px` : '';
			}
			const y = line();
			const scrollable = pane.scrollHeight > pane.clientHeight + 1;
			previous = earlier() || (scrollable && !!turns.length && top(turns[0]) < y - 2);
			next = scrollable && !!turns.length && top(turns[turns.length - 1]) > y + 2;
		};

		let frame = 0;
		jump = async (up) => {
			cancelAnimationFrame(frame);
			while (section.isConnected) {
				const y = line();
				const rows = Array.from(turns);
				const row = up ? rows.findLast((r) => top(r) < y - 2) : rows.find((r) => top(r) > y + 2);
				if (row) {
					autoScroll = false;
					const target = pane.scrollTop + top(row) - y;
					const needed = spaceFor(target);
					tail.style.height = needed > 0 ? `${needed}px` : '';
					pane.scrollTop = target;
					// Prepending virtualized rows replaces estimated heights on the next paint.
					frame = requestAnimationFrame(() => {
						frame = requestAnimationFrame(() => {
							if (section.contains(row)) pane.scrollTop += top(row) - line();
						});
					});
					refresh();
					return;
				}
				if (!up || !earlier() || !(await loadEarlierTurns())) break;
			}
		};

		const resize = new ResizeObserver(refresh);
		resize.observe(section);
		resize.observe(pane);
		pane.addEventListener('scroll', refresh, { passive: true });
		return () => {
			cancelAnimationFrame(frame);
			resize.disconnect();
			pane.removeEventListener('scroll', refresh);
			tail.style.height = '';
		};
	});
</script>

<div class="absolute bottom-4 inset-x-0 flex justify-center items-center gap-1.5 z-30 pointer-events-none">
	{#each [true, false] as up}
		{@const label = up ? $i18n.t('Previous assistant message') : $i18n.t('Next assistant message')}
		<button
			type="button"
			aria-label={label}
			title={label}
			class="bg-base-0 border border-base-100 dark:border-none dark:bg-base-0/20 p-1.5 rounded-full pointer-events-auto disabled:opacity-40 disabled:cursor-not-allowed"
			disabled={up ? !previous : !next}
			on:click={() => jump(up)}
		>
			<svg viewBox="0 0 20 20" fill="currentColor" class="w-5 h-5" class:rotate-180={up} aria-hidden="true">
				<path
					fill-rule="evenodd"
					d="M10 3a.75.75 0 01.75.75v10.638l3.96-4.158a.75.75 0 111.08 1.04l-5.25 5.5a.75.75 0 01-1.08 0l-5.25-5.5a.75.75 0 111.08-1.04l3.96 4.158V3.75A.75.75 0 0110 3z"
					clip-rule="evenodd"
				/>
			</svg>
		</button>
	{/each}
</div>
