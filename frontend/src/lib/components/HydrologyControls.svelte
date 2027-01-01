<script lang="ts">
	/**
	 * The water layers of the map: one switch for all of them, and one each.
	 *
	 * A row's marker is drawn as the layer is on the map, so the panel is also
	 * the key.
	 */
	import type { Overlay } from '$lib/site';

	interface Props {
		/** The profile's overlays. A layer it doesn't carry has no row. */
		overlays: readonly Overlay[];
		rivers: boolean;
		dams: boolean;
		gauges: boolean;
		watersheds: boolean;
	}
	let {
		overlays, rivers = $bindable(), dams = $bindable(), gauges = $bindable(),
		watersheds = $bindable()
	}: Props = $props();

	const layers = $derived([
		{ overlay: 'rivers', name: 'Rivers', note: 'USGS', on: rivers,
			set: (v: boolean) => { rivers = v; } },
		{ overlay: 'reservoirs', name: 'Dams', note: 'sized by storage', on: dams,
			set: (v: boolean) => { dams = v; } },
		{ overlay: 'stream_gauges', name: 'Stream gauges', note: 'NWM · USGS', on: gauges,
			set: (v: boolean) => { gauges = v; } },
		{ overlay: 'watersheds', name: 'Watersheds', note: 'HUC-8', on: watersheds,
			set: (v: boolean) => { watersheds = v; } }
	].filter((l) => (overlays as readonly string[]).includes(l.overlay)));
	const onCount = $derived(layers.filter((l) => l.on).length);
	const state = $derived(onCount === 0 ? 'OFF'
		: onCount === layers.length ? 'ON' : `${onCount} of ${layers.length}`);

	/** Turn all the layers off if any is on, and on otherwise. */
	function toggleAll(): void {
		const on = onCount === 0;
		for (const layer of layers) layer.set(on);
	}
</script>

{#snippet marker(overlay: string, on: boolean)}
	<svg
		viewBox="0 0 16 10" width="16" height="10" aria-hidden="true"
		class="shrink-0 {!on ? 'text-[var(--color-faint)]'
			: overlay === 'reservoirs' ? 'text-[var(--color-dam)]' : 'text-[var(--color-info)]'}"
	>
		{#if overlay === 'rivers'}
			<path d="M1 7 C5 1 9 10 15 3" fill="none" stroke="currentColor" stroke-width="2"
				stroke-linecap="round" />
		{:else if overlay === 'reservoirs'}
			<circle cx="8" cy="5" r="3.5" fill="none" stroke="currentColor" stroke-width="2" />
		{:else if overlay === 'stream_gauges'}
			<circle cx="8" cy="5" r="3.5" fill="currentColor" />
		{:else}
			<path d="M1 5 H15" fill="none" stroke="currentColor" stroke-width="1.5"
				stroke-dasharray="4 2" />
		{/if}
	</svg>
{/snippet}

{#if layers.length > 0}
	<button
		class="flex items-center justify-between border-t border-[var(--color-border)] px-3 py-2 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
		onclick={toggleAll}
		aria-pressed={onCount === 0 ? 'false' : onCount === layers.length ? 'true' : 'mixed'}
		title="Turn all the water layers on or off"
		data-hydrology-all
	>
		<span class="flex items-center gap-2">
			<span
				class="inline-block h-2 w-2 rounded-full {onCount > 0
					? 'bg-[var(--color-info)]' : 'bg-[var(--color-faint)]'}"
			></span>
			<span class="text-[var(--color-default)]">Hydrology</span>
		</span>
		<span class="num text-[12px] {onCount > 0 ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
			{state}
		</span>
	</button>
	<div class="ml-4 flex flex-col border-b border-l border-[var(--color-border)] pb-1">
		{#each layers as layer (layer.overlay)}
			<button
				class="flex items-center justify-between py-1.5 pl-2 pr-3 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
				onclick={() => layer.set(!layer.on)}
				aria-pressed={layer.on}
				data-hydrology={layer.overlay}
			>
				<span class="flex items-center gap-2">
					{@render marker(layer.overlay, layer.on)}
					<span class="text-[var(--color-default)]">{layer.name}</span>
					<span class="text-[12px] text-[var(--color-faint)]">{layer.note}</span>
				</span>
				<span class="num text-[12px] {layer.on ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
					{layer.on ? 'ON' : 'OFF'}
				</span>
			</button>
		{/each}
	</div>
{/if}
