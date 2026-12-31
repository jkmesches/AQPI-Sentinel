<!-- All the servers that push their vitals, one row each, for signed-in users. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import ServersGate from '$lib/components/ServersGate.svelte';
	import StatusDot from '$lib/components/StatusDot.svelte';
	import { fmtAge } from '$lib/format';
	import {
		byUrgency,
		fetchServers,
		groupOf,
		meanOf,
		peakOf,
		ServersError,
		showValue,
		staleAge,
		worstItem,
		type ServerInfo,
		type ServerList
	} from '$lib/servers';
	import { auth } from '$lib/stores/auth.svelte';

	const REFRESH_MS = 30_000;

	let list = $state<ServerList | null>(null);
	let failure = $state<{ status: number | null; message: string } | null>(null);

	async function load(): Promise<void> {
		if (!auth.user) return;
		try {
			list = await fetchServers();
			failure = null;
		} catch (e) {
			failure = {
				status: e instanceof ServersError ? e.status : null,
				message: e instanceof Error ? e.message : String(e)
			};
		}
	}

	onMount(() => {
		const timer = setInterval(() => {
			if (!document.hidden) void load();
		}, REFRESH_MS);
		return () => clearInterval(timer);
	});
	$effect(() => {
		if (auth.user) void load();
	});

	interface Cell {
		label: string;
		value: string;
		note?: string;
		path?: string;
	}

	/** The readings worth comparing between servers, in column order. */
	function cells(server: ServerInfo): Cell[] {
		const data = server.newest?.data ?? {};
		const own = groupOf(data, 'values');
		const cores = peakOf(own.cores);
		const disk = worstItem(data, 'filesystems', 'used_pct');
		const nfs = worstItem(data, 'nfs', 'rtt_ms');
		return [
			{
				label: 'Load',
				value: showValue(meanOf(own.load1)),
				note: cores === null ? '' : `of ${showValue(cores)} cores`
			},
			{ label: 'Memory', value: showValue(meanOf(own.mem_used_pct), '%') },
			{ label: 'Waiting on disk', value: showValue(meanOf(own.cpu_iowait_pct), '%') },
			{ label: 'Blocked tasks', value: showValue(peakOf(own.blocked)) },
			{ label: 'Fullest disk', value: showValue(disk?.value, '%'), path: disk?.name },
			{ label: 'Slowest NFS', value: showValue(nfs?.value, 'ms'), path: nfs?.name }
		];
	}

	const HEADINGS = [
		'Load',
		'Memory',
		'Waiting on disk',
		'Blocked tasks',
		'Fullest disk',
		'Slowest NFS'
	];

	function age(server: ServerInfo): string {
		if (!server.received_at || !list) return 'never';
		return `${fmtAge((Date.parse(list.now) - Date.parse(server.received_at)) / 1000)} ago`;
	}
	const servers = $derived(byUrgency(list?.servers ?? []));
	/** Says how old the readings are when they are not current, or an empty string. */
	function oldText(server: ServerInfo): string {
		const age = list ? staleAge(server, list.now) : null;
		return age === null ? '' : `Readings from ${fmtAge(age / 1000)} ago`;
	}
	const bad = $derived((list?.servers ?? []).filter((s) => s.state === 'fail' || s.state === 'warn'));
</script>

<!-- A mount path that wraps after a slash when it can. -->
{#snippet mountPath(path: string)}
	{#each path.split('/') as part, i (i)}{#if i > 0}/<wbr />{/if}{part}{/each}
{/snippet}

<div class="h-full overflow-y-auto">
	<ServersGate status={failure?.status ?? null}>
		<div class="mx-auto max-w-[1400px] px-4 py-4">
			<header class="mb-3 flex flex-wrap items-baseline gap-x-4 gap-y-1">
				<h1 class="text-[15px] font-semibold tracking-wide text-[var(--color-bright)]">Servers</h1>
				{#if list}
					<span class="text-[12px] text-[var(--color-muted)]">
						{list.servers.length} set up{bad.length ? `, ${bad.length} with a problem` : ''}
					</span>
				{/if}
				<a
					class="ml-auto py-1 text-[12px] text-[var(--color-muted)] underline underline-offset-2 md:hidden"
					href="/m/more">Phone view</a
				>
			</header>

			{#if failure}
				<p class="mb-3 text-[12px] text-[var(--color-error)]" role="alert">
					Couldn't load the servers ({failure.message}).
					{list ? 'Showing the last ones loaded.' : ''}
				</p>
			{/if}
			{#each list?.problems ?? [] as problem (problem)}
				<p class="mb-3 text-[12px] text-[var(--color-warn)]">
					In the server setting, {problem}.
				</p>
			{/each}

			{#if !list && !failure}
				<p class="text-[13px] text-[var(--color-muted)]">Loading…</p>
			{:else if list}
				<!-- A table from 1280 px, since its columns need about 1200, and cards below that. -->
				<table class="panel hidden w-full text-left text-[13px] xl:table">
					<thead>
						<tr class="border-b border-[var(--color-border)]">
							<th class="label px-3 py-2" scope="col">Server</th>
							<th class="label px-3 py-2" scope="col">State</th>
							{#each HEADINGS as heading (heading)}
								<th class="label px-3 py-2 text-right" scope="col">{heading}</th>
							{/each}
							<th class="label px-3 py-2 text-right" scope="col">Last report</th>
						</tr>
					</thead>
					<tbody>
						{#each servers as server (server.number)}
							{@const old = oldText(server)}
							<tr
								class="border-b border-[var(--color-border)] align-top last:border-0 {server.state ===
								'fail'
									? 'row-bad'
									: 'row-hover'}"
							>
								<th class="px-3 py-2 font-normal" scope="row">
									<a
										class="font-medium text-[var(--color-bright)] underline underline-offset-2 [overflow-wrap:anywhere]"
										href="/servers/{server.number}">{server.name}</a
									>
									<div class="text-[12px] text-[var(--color-faint)]">
										public as Server {server.number}
									</div>
								</th>
								<td class="px-3 py-2">
									<span class="flex items-baseline gap-2">
										<StatusDot status={server.state} />
										<span>{server.summary}</span>
									</span>
									{#if server.detail}
										<div
											class="min-w-[12rem] pl-4 text-[12px] text-[var(--color-muted)] [overflow-wrap:anywhere]"
										>
											{server.detail}
										</div>
									{/if}
									{#if old && !server.detail}
										<div class="pl-4 text-[12px] text-[var(--color-muted)]">{old}</div>
									{/if}
								</td>
								{#each cells(server) as cell (cell.label)}
									<td class="px-3 py-2 text-right">
										<span class="num {old ? 'text-[var(--color-faint)]' : ''}">{cell.value}</span>
										{#if cell.note}
											<div class="whitespace-nowrap text-[12px] text-[var(--color-faint)]">
												{cell.note}
											</div>
										{/if}
										{#if cell.path}
											<div
												class="min-w-[8rem] text-[12px] text-[var(--color-faint)] [overflow-wrap:anywhere]"
											>
												{@render mountPath(cell.path)}
											</div>
										{/if}
									</td>
								{/each}
								<td class="num whitespace-nowrap px-3 py-2 text-right">{age(server)}</td>
							</tr>
						{/each}
					</tbody>
				</table>

				<ul class="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:hidden">
					{#each servers as server (server.number)}
						{@const old = oldText(server)}
						<li class="panel min-w-0 p-3 text-[13px]">
							<a
								class="inline-block max-w-full py-1 font-medium text-[var(--color-bright)] underline underline-offset-2 [overflow-wrap:anywhere]"
								href="/servers/{server.number}">{server.name}</a
							>
							<span class="ml-1 text-[12px] text-[var(--color-faint)]">
								public as Server {server.number}
							</span>
							<div class="mt-1 flex items-baseline gap-2">
								<StatusDot status={server.state} />
								<span class="min-w-0">
									{server.summary}
									{#if server.detail}
										<span
											class="block text-[12px] text-[var(--color-muted)] [overflow-wrap:anywhere]"
										>
											{server.detail}
										</span>
									{/if}
									{#if old && !server.detail}
										<span class="block text-[12px] text-[var(--color-muted)]">{old}</span>
									{/if}
								</span>
							</div>
							<dl class="mt-2 grid grid-cols-2 gap-x-3 gap-y-1.5">
								{#each cells(server) as cell (cell.label)}
									<div class="min-w-0">
										<dt class="text-[12px] text-[var(--color-muted)]">{cell.label}</dt>
										<dd>
											<span class="num {old ? 'text-[var(--color-faint)]' : ''}">{cell.value}</span>
											{#if cell.note}
												<span class="text-[12px] text-[var(--color-faint)]">{cell.note}</span>
											{/if}
											{#if cell.path}
												<span
													class="block text-[12px] text-[var(--color-faint)] [overflow-wrap:anywhere]"
													>{@render mountPath(cell.path)}</span
												>
											{/if}
										</dd>
									</div>
								{/each}
							</dl>
							<p class="mt-2 text-[12px] text-[var(--color-muted)]">Last report {age(server)}</p>
						</li>
					{/each}
				</ul>
			{/if}
		</div>
	</ServersGate>
</div>
