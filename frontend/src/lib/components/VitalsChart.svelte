<!--
  One chart of a server's readings. The axis starts at zero, a gap in a line is time without
  readings, and the chosen point is shared through `hovered`, so all the charts of a page show the
  same moment. A mouse chooses it while it is over a chart, and a tap or the arrow keys keep it.
-->
<script lang="ts">
	import { CURRENT_MS, showValue, type Chart } from '$lib/servers';
	import {
		highestOf,
		indexAfterKey,
		indexAt,
		lastValue,
		linePath,
		niceTop,
		timeTicks,
		xOf,
		yOf
	} from '$lib/vitalsChart';

	interface Props {
		chart: Chart;
		/** The start of the first point, ms since 1970. */
		start: number;
		stepMs: number;
		count: number;
		/** Which value of each point to draw. */
		show: 'mean' | 'peak';
		/** Times of restarts, ms since 1970. */
		boots: readonly number[];
		/** The point chosen in any chart of the page. */
		hovered: number | null;
		/** The time the numbers belong to, or null for the present. */
		at: string | null;
		onhover: (index: number | null) => void;
	}

	let { chart, start, stepMs, count, show, boots, hovered, at, onhover }: Props = $props();

	const HEIGHT = 132;
	let width = $state(480);
	const box = $derived({ left: 44, top: 8, width: Math.max(40, width - 52), height: 98 });

	// A total has no maximum, so it draws its amount per minute either way.
	const lines = $derived(
		chart.lines.map((l) => ({
			name: l.name,
			color: `var(--color-series-${l.slot + 1})`,
			values: show === 'peak' && l.peak.some((v) => v !== null) ? l.peak : l.mean
		}))
	);
	const top = $derived(chart.top ?? niceTop(highestOf(lines.map((l) => l.values))));
	const paths = $derived(lines.map((l) => linePath(l.values, top, box)));
	const end = $derived(start + count * stepMs);
	const ticks = $derived(timeTicks(start, end, Math.max(2, Math.floor(box.width / 90))));
	const xAt = (t: number) => box.left + ((t - start) / (end - start)) * box.width;
	const restarts = $derived(boots.filter((t) => t >= start && t <= end));

	// The last point may still be waiting for its readings, so the one before it counts too.
	const recent = $derived(Math.max(2, Math.ceil(CURRENT_MS / stepMs)));
	const shown = (values: readonly (number | null)[]) =>
		hovered === null ? lastValue(values, recent) : (values[hovered] ?? null);

	const spoken = $derived(
		(at ? `${at}: ` : '') +
			lines.map((l) => `${l.name} ${showValue(shown(l.values), chart.unit)}`).join(', ')
	);

	function move(e: PointerEvent): void {
		const area = e.currentTarget as SVGElement;
		onhover(indexAt(e.clientX - area.getBoundingClientRect().left, count, box));
	}
	function leave(e: PointerEvent): void {
		// Lifting a finger also leaves the chart, and the numbers must stay to be read.
		if (e.pointerType === 'mouse') onhover(null);
	}
	function key(e: KeyboardEvent): void {
		const next = e.key === 'Escape' ? null : indexAfterKey(e.key, hovered, count);
		if (next === undefined) return;
		e.preventDefault();
		onhover(next);
	}
</script>

<figure class="panel min-w-0 px-2 py-2">
	<figcaption class="flex items-baseline gap-2 px-1 text-[12px]">
		<span class="font-medium text-[var(--color-bright)]">{chart.title}</span>
		{#if chart.unit}<span class="text-[var(--color-faint)]">{chart.unit}</span>{/if}
		{#if at}<span class="num ml-auto whitespace-nowrap text-[var(--color-muted)]">{at}</span>{/if}
	</figcaption>

	<div class="min-w-0" bind:clientWidth={width}>
		<svg
			class="block w-full"
			viewBox="0 0 {width} {HEIGHT}"
			height={HEIGHT}
			role="slider"
			tabindex="0"
			aria-label={chart.title}
			aria-valuemin={0}
			aria-valuemax={count - 1}
			aria-valuenow={hovered ?? count - 1}
			aria-valuetext={spoken}
			onpointermove={move}
			onpointerdown={move}
			onpointerleave={leave}
			onkeydown={key}
		>
			{#each [0, 0.5, 1] as share (share)}
				{@const y = yOf(top * share, top, box)}
				<line x1={box.left} x2={box.left + box.width} y1={y} y2={y} stroke="var(--color-border)" />
				<text class="num tick" x={box.left - 6} y={y + 4} text-anchor="end">
					{showValue(top * share)}
				</text>
			{/each}
			{#each ticks as tick (tick.at)}
				{@const x = xAt(tick.at)}
				{#if x > box.left + 14 && x < box.left + box.width - 14}
					<text class="num tick" {x} y={HEIGHT - 6} text-anchor="middle">{tick.label}</text>
				{/if}
			{/each}
			{#each restarts as t (t)}
				<line
					class="restart"
					x1={xAt(t)}
					x2={xAt(t)}
					y1={box.top}
					y2={box.top + box.height}
				/>
			{/each}
			{#each paths as d, i (lines[i]?.name ?? i)}
				<path class="line" {d} stroke={lines[i]?.color} />
			{/each}
			{#if hovered !== null}
				{@const x = xOf(hovered, count, box)}
				<line
					x1={x}
					x2={x}
					y1={box.top}
					y2={box.top + box.height}
					stroke="var(--color-muted)"
				/>
				{#each lines as l (l.name)}
					{@const v = l.values[hovered]}
					{#if v !== null && v !== undefined}
						<circle class="dot" cx={x} cy={yOf(v, top, box)} r="4" fill={l.color} />
					{/if}
				{/each}
			{/if}
		</svg>
	</div>

	<ul class="flex flex-wrap gap-x-4 gap-y-1 px-1 text-[12px]">
		{#each lines as l (l.name)}
			<li class="flex min-w-0 items-center gap-1.5">
				<span class="h-0.5 w-3 shrink-0" style="background:{l.color}" aria-hidden="true"></span>
				<span class="min-w-0 break-all text-[var(--color-muted)]">{l.name}</span>
				<span class="num whitespace-nowrap text-[var(--color-default)]">
					{showValue(shown(l.values), chart.unit)}
				</span>
			</li>
		{/each}
	</ul>
</figure>

<style>
	svg {
		touch-action: pan-y;
	}
	.tick {
		fill: var(--color-faint);
		font-size: 12px;
	}
	.line {
		fill: none;
		stroke-width: 2;
		stroke-linejoin: round;
		stroke-linecap: round;
	}
	.dot {
		stroke: var(--color-surface);
		stroke-width: 2;
	}
	.restart {
		stroke: var(--color-warn);
		stroke-dasharray: 3 3;
	}
</style>
