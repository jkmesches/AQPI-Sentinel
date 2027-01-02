<script lang="ts">
	/** The map panel's switch for the cameras, with the key to their markers below it. */
	import { CAMERA_AGES, CAMERA_COLORS, CAMERA_KINDS } from '$lib/map/layers/cameras';
	import { theme } from '$lib/stores/theme.svelte';

	let { on = $bindable() }: { on: boolean } = $props();
	const colors = $derived(CAMERA_COLORS[theme.resolved]);
	const row = 'flex items-center gap-3 px-3 pb-2 text-[12px] text-[var(--color-muted)]';
</script>

{#snippet marker(path: string, color: string)}
	<svg viewBox="0 0 20 14" width="17" height="12" aria-hidden="true" class="shrink-0">
		<path d={path} fill={color} fill-rule="evenodd" />
	</svg>
{/snippet}

<div class="border-b border-[var(--color-border)]">
	<button
		class="flex w-full items-center justify-between px-3 py-2 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
		onclick={() => (on = !on)}
		aria-pressed={on}
		data-cameras
	>
		<span class="-ml-1 flex items-center gap-1">
			{@render marker(CAMERA_KINDS[0].path, on ? colors.new : colors.old)}
			<span class="text-[var(--color-default)]">Cameras</span>
		</span>
		<span class="num text-[12px] {on ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
			{on ? 'ON' : 'OFF'}
		</span>
	</button>
	{#if on}
		<div class={row} data-camera-kinds>
			{#each CAMERA_KINDS as { id, name, meaning, path } (id)}
				<span class="flex items-center gap-1" title={meaning}>
					{@render marker(path, colors.new)}{name}
				</span>
			{/each}
		</div>
		<div class={row} data-camera-key>
			{#each CAMERA_AGES as { id, name, meaning } (id)}
				<span class="flex items-center gap-1" title={meaning}>
					<span
						class="h-2.5 w-2.5 shrink-0 rounded-full"
						style:background={colors[id]}
						aria-hidden="true"
					></span>{name}
				</span>
			{/each}
		</div>
	{/if}
</div>
