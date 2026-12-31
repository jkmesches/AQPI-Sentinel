<!-- One server in detail, for signed-in users: its facts, its problems, and its readings over time. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { page } from '$app/state';
	import ServersGate from '$lib/components/ServersGate.svelte';
	import StatusDot from '$lib/components/StatusDot.svelte';
	import VitalsChart from '$lib/components/VitalsChart.svelte';
	import { fmtAge } from '$lib/format';
	import {
		fetchPlot,
		fetchServers,
		groupOf,
		peakOf,
		RANGES,
		sections,
		ServersError,
		showValue,
		staleAge,
		type Plot,
		type ServerList
	} from '$lib/servers';
	import { auth } from '$lib/stores/auth.svelte';

	const REFRESH_MS = 60_000;

	const number = $derived(Number(page.params.number));
	let hours = $state<number>(24);
	/** The end of the period, or null to follow the present. */
	let until = $state<string | null>(null);
	let show = $state<'mean' | 'peak'>('mean');
	let picked = $state<Record<string, string>>({});
	let hovered = $state<number | null>(null);

	let list = $state<ServerList | null>(null);
	let plot = $state.raw<Plot | null>(null);
	let loading = $state(false);
	interface Failure {
		status: number | null;
		message: string;
	}
	let listFailure = $state<Failure | null>(null);
	let plotFailure = $state<Failure | null>(null);
	const failure = $derived(plotFailure ?? listFailure);
	let tick = $state(0);

	onMount(() => {
		const timer = setInterval(() => {
			if (!document.hidden) tick += 1;
		}, REFRESH_MS);
		return () => clearInterval(timer);
	});

	// The server's state is always the present one, also beside a plot of an earlier period.
	$effect(() => {
		void tick;
		if (!auth.user) return;
		const wanted = new AbortController();
		void loadList(wanted.signal);
		return () => wanted.abort();
	});
	$effect(() => {
		if (until === null) void tick;
		if (!auth.user) return;
		const wanted = new AbortController();
		void loadPlot(number, hours, until, wanted.signal);
		return () => wanted.abort();
	});

	function failureOf(e: unknown): Failure {
		return {
			status: e instanceof ServersError ? e.status : null,
			message: e instanceof Error ? e.message : String(e)
		};
	}
	async function loadList(signal: AbortSignal): Promise<void> {
		try {
			const servers = await fetchServers(signal);
			if (signal.aborted) return;
			list = servers;
			listFailure = null;
		} catch (e) {
			if (!signal.aborted) listFailure = failureOf(e);
		}
	}
	async function loadPlot(
		server: number,
		span: number,
		end: string | null,
		signal: AbortSignal
	): Promise<void> {
		loading = true;
		try {
			const drawn = await fetchPlot(server, span, end, signal);
			if (signal.aborted) return;
			plot = drawn;
			plotFailure = null;
		} catch (e) {
			if (!signal.aborted) plotFailure = failureOf(e);
		} finally {
			if (!signal.aborted) loading = false;
		}
	}

	/** Forget the chosen point on a tap outside the charts. */
	function tapped(e: PointerEvent): void {
		if (!(e.target instanceof Element && e.target.closest('[role="slider"]'))) hovered = null;
	}

	const server = $derived(list?.servers.find((s) => s.number === number) ?? null);
	const old = $derived(server && list ? staleAge(server, list.now) : null);
	const data = $derived(server?.newest?.data ?? {});
	const drawn = $derived(plot ? sections(plot.series, picked) : []);
	const start = $derived(plot ? Date.parse(plot.start) : 0);
	const boots = $derived((plot?.boots ?? []).map((t) => Date.parse(t)));

	const utc = (t: number | string) => new Date(t).toISOString().slice(0, 16).replace('T', ' ') + 'Z';
	/** The time of the numbers under the charts, or null when they are the present ones. */
	const numbersAt = $derived.by((): string | null => {
		if (!plot) return null;
		if (hovered !== null) return utc(start + hovered * plot.step_s * 1000);
		return until === null ? null : utc(plot.end);
	});

	interface Fact {
		label: string;
		value: string;
	}
	const facts = $derived.by((): Fact[] => {
		if (!server || !list) return [];
		const own = groupOf(data, 'values');
		const uptime = peakOf(own.uptime_s);
		const memory = peakOf(own.mem_total_mb);
		const offset = server.clock_offset_s;
		const seen = server.received_at
			? `${fmtAge((Date.parse(list.now) - Date.parse(server.received_at)) / 1000)} ago`
			: 'never';
		return [
			{ label: 'Last report', value: seen },
			{ label: 'Up for', value: uptime === null ? '—' : fmtAge(uptime) },
			{ label: 'Cores', value: showValue(peakOf(own.cores)) },
			{ label: 'Memory', value: memory === null ? '—' : showValue(memory / 1024, 'GB') },
			{ label: 'Clock', value: offset === null ? '—' : clockText(offset) },
			{ label: 'Restart needed', value: flagText(data.reboot_needed) },
			{ label: 'Script', value: server.script || '—' },
			{ label: 'Since', value: server.first_at ? utc(server.first_at) : '—' }
		];
	});

	function clockText(offset: number): string {
		// The time in the message has whole seconds, and the message takes a moment to arrive.
		if (Math.abs(offset) < 3) return 'in step';
		return `${fmtAge(Math.abs(offset))} ${offset > 0 ? 'ahead' : 'behind'}`;
	}
	function flagText(value: unknown): string {
		return value === true ? 'yes' : value === false ? 'no' : '—';
	}
	const failedUnits = $derived(Array.isArray(data.failed_units) ? data.failed_units.map(String) : []);
	const filesystems = $derived(
		Object.entries(groupOf(data, 'filesystems')).map(([mount]) => {
			const readings = groupOf(groupOf(data, 'filesystems'), mount);
			return {
				mount,
				used: peakOf(readings.used_pct),
				inodes: peakOf(readings.inodes_pct),
				free: peakOf(readings.free_gb)
			};
		})
	);

	function shift(direction: -1 | 1): void {
		const end = (until ? Date.parse(until) : Date.now()) + direction * hours * 3_600_000;
		until = end >= Date.now() ? null : new Date(end).toISOString();
		hovered = null;
	}
	function choose(span: number): void {
		hours = span;
		hovered = null;
	}
	const pointText = $derived(
		!plot
			? ''
			: plot.step_s < 3600
				? `${plot.step_s / 60} min per point`
				: `${plot.step_s / 3600} h per point`
	);
	const button = 'border px-2.5 py-1.5 text-[12px]';
	const on = 'border-[var(--color-ok)] text-[var(--color-bright)] bg-[var(--color-elevated)]';
	const off =
		'border-[var(--color-border-strong)] text-[var(--color-muted)] hover:text-[var(--color-bright)]';
</script>

<svelte:window onpointerdown={tapped} />

<div class="h-full overflow-y-auto">
	<ServersGate status={failure?.status ?? null}>
		<div class="mx-auto max-w-[1400px] px-4 py-4">
			<nav class="mb-1 text-[12px]" aria-label="Breadcrumb">
				<a
					class="inline-block py-1 text-[var(--color-muted)] underline underline-offset-2 hover:text-[var(--color-bright)]"
					href="/servers">All servers</a
				>
				<a
					class="ml-4 inline-block py-1 text-[var(--color-muted)] underline underline-offset-2 md:hidden"
					href="/m/more">Phone view</a
				>
			</nav>
			<header class="mb-3">
				<h1 class="break-all text-[18px] font-semibold text-[var(--color-bright)]">
					{server?.name ?? plot?.name ?? 'Server'}
				</h1>
				{#if server}
					<p class="mt-1 flex flex-wrap items-baseline gap-x-2 text-[13px]">
						<StatusDot status={server.state} />
						<span>{server.summary}</span>
						{#if server.detail}
							<span class="break-all text-[var(--color-muted)]">{server.detail}</span>
						{/if}
						<span class="text-[12px] text-[var(--color-faint)]">public as Server {server.number}</span>
					</p>
				{/if}
			</header>

			{#if failure}
				<p class="mb-3 text-[12px] text-[var(--color-error)]" role="alert">
					Couldn't load this server ({failure.message}).
					{plot ? 'Showing the last readings loaded.' : ''}
				</p>
			{/if}

			{#if server}
				<dl class="panel mb-4 grid grid-cols-2 gap-x-4 gap-y-2 p-3 sm:grid-cols-4 xl:grid-cols-8">
					{#each facts as fact (fact.label)}
						<div class="min-w-0">
							<dt class="text-[12px] text-[var(--color-muted)]">{fact.label}</dt>
							<dd class="num break-words text-[13px] text-[var(--color-bright)]">{fact.value}</dd>
						</div>
					{/each}
				</dl>
				{#if failedUnits.length}
					<p class="mb-4 break-words text-[13px] text-[var(--color-warn)]">
						Failed services: <span class="num">{failedUnits.join(', ')}</span>
					</p>
				{/if}
			{/if}

			<div class="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2">
				<div class="flex flex-wrap gap-1" role="group" aria-label="Period">
					{#each RANGES as range (range.hours)}
						<button
							type="button"
							class="{button} {hours === range.hours ? on : off}"
							aria-pressed={hours === range.hours}
							onclick={() => choose(range.hours)}>{range.label}</button
						>
					{/each}
				</div>
				<div class="flex gap-1" role="group" aria-label="Move the period">
					<button type="button" class="{button} {off}" onclick={() => shift(-1)}>Earlier</button>
					<button
						type="button"
						class="{button} {off} disabled:opacity-60"
						disabled={until === null}
						onclick={() => shift(1)}>Later</button
					>
					<button
						type="button"
						class="{button} {until === null ? on : off}"
						aria-pressed={until === null}
						onclick={() => (until = null)}>Now</button
					>
				</div>
				<div class="flex gap-1" role="group" aria-label="Value to draw">
					<button
						type="button"
						class="{button} {show === 'mean' ? on : off}"
						aria-pressed={show === 'mean'}
						onclick={() => (show = 'mean')}>Average</button
					>
					<button
						type="button"
						class="{button} {show === 'peak' ? on : off}"
						aria-pressed={show === 'peak'}
						onclick={() => (show = 'peak')}>Highest</button
					>
				</div>
				{#if plot}
					<p class="num text-[12px] text-[var(--color-muted)]">
						{utc(plot.start)} to {utc(plot.end)}, {pointText}
						{#if loading}<span class="text-[var(--color-faint)]">loading…</span>{/if}
					</p>
				{/if}
			</div>

			{#if !plot && !failure}
				<p class="text-[13px] text-[var(--color-muted)]">Loading…</p>
			{:else if plot && !drawn.length}
				<p class="panel p-4 text-[13px] text-[var(--color-muted)]">No readings in this period.</p>
			{/if}

			{#if plot}
				{#each drawn as section (section.id)}
					<section class="mb-5" aria-label={section.title}>
						<header class="mb-2 flex flex-wrap items-center gap-3">
							<h2 class="text-[13px] font-semibold text-[var(--color-bright)]">{section.title}</h2>
							{#if section.items.length > 1}
								<label class="flex min-w-0 items-center gap-2 text-[12px] text-[var(--color-muted)]">
									Show
									<select
										class="min-w-0 max-w-[16rem] border border-[var(--color-border-control)] bg-[var(--color-surface)] px-2 py-1.5 text-[12px] text-[var(--color-default)]"
										value={picked[section.id] ?? ''}
										onchange={(e) => (picked[section.id] = e.currentTarget.value)}
									>
										<option value="">
											{section.hidden
												? `the busiest of ${section.items.length}`
												: `all ${section.items.length}`}
										</option>
										{#each section.items as item (item)}
											<option value={item}>{item}</option>
										{/each}
									</select>
								</label>
							{/if}
						</header>
						<div class="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
							{#each section.charts as chart (chart.id)}
								<VitalsChart
									{chart}
									{start}
									stepMs={plot.step_s * 1000}
									count={plot.count}
									{show}
									{boots}
									{hovered}
									at={numbersAt}
									onhover={(i) => (hovered = i)}
								/>
							{/each}
						</div>
					</section>
				{/each}

				<div class="grid gap-4 md:grid-cols-2">
					<section class="panel min-w-0 p-3" aria-label="Blocked processes">
						<h2 class="text-[13px] font-semibold text-[var(--color-bright)]">Blocked processes</h2>
						{#if plot.blocked.length}
							<table class="mt-2 w-full text-left text-[13px]">
								<thead>
									<tr class="text-[12px] text-[var(--color-muted)]">
										<th class="py-1 font-normal" scope="col">Process</th>
										<th class="py-1 text-right font-normal" scope="col">Most at once</th>
										<th class="py-1 text-right font-normal" scope="col">When</th>
									</tr>
								</thead>
								<tbody>
									{#each plot.blocked as process (process.name)}
										<tr class="border-t border-[var(--color-border)]">
											<th class="num break-all py-1 pr-2 font-normal" scope="row">{process.name}</th>
											<td class="num py-1 text-right">{showValue(process.peak)}</td>
											<td class="num whitespace-nowrap py-1 pl-2 text-right">{utc(process.at)}</td>
										</tr>
									{/each}
								</tbody>
							</table>
						{:else}
							<p class="mt-2 text-[13px] text-[var(--color-muted)]">None in this period.</p>
						{/if}
						{#if plot.boots.length}
							<p class="mt-3 text-[12px] text-[var(--color-muted)]">
								Restarted <span class="num">{plot.boots.map(utc).join(', ')}</span>, dashed in the
								charts.
							</p>
						{/if}
					</section>

					<section class="panel min-w-0 p-3" aria-labelledby="filesystems-title">
						<h2
							id="filesystems-title"
							class="text-[13px] font-semibold text-[var(--color-bright)]"
						>
							{old === null ? 'Filesystems now' : `Filesystems ${fmtAge(old / 1000)} ago`}
						</h2>
						{#if filesystems.length}
							<table class="mt-2 w-full text-left text-[13px]">
								<thead>
									<tr class="text-[12px] text-[var(--color-muted)]">
										<th class="py-1 font-normal" scope="col">Mounted on</th>
										<th class="py-1 text-right font-normal" scope="col">Used</th>
										<th class="py-1 text-right font-normal" scope="col">Free</th>
										<th class="py-1 text-right font-normal" scope="col">Inodes</th>
									</tr>
								</thead>
								<tbody>
									{#each filesystems as disk (disk.mount)}
										<tr class="border-t border-[var(--color-border)]">
											<th class="num break-all py-1 pr-2 font-normal" scope="row">{disk.mount}</th>
											<td class="num py-1 text-right">{showValue(disk.used, '%')}</td>
											<td class="num whitespace-nowrap py-1 pl-2 text-right">
												{showValue(disk.free, 'GB')}
											</td>
											<td class="num py-1 pl-2 text-right">{showValue(disk.inodes, '%')}</td>
										</tr>
									{/each}
								</tbody>
							</table>
						{:else}
							<p class="mt-2 text-[13px] text-[var(--color-muted)]">None reported.</p>
						{/if}
					</section>
				</div>
			{/if}
		</div>
	</ServersGate>
</div>
