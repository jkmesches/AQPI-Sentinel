<script lang="ts">
	/** /m/uptime — vertical version of the desktop timeline grid.
	 *
	 *  Rows = time buckets, newest at the top. Columns = checks, grouped
	 *  per subtab (Connectivity / Products / Radar). The grid scrolls
	 *  horizontally when columns overflow the viewport so the data model
	 *  stays identical to the desktop view — one square per (check, bucket).
	 *
	 *  Tap a cell to drill into what happened in that bucket for that
	 *  check (reuses MobileDrillDown).
	 */
	import { onMount, onDestroy, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/state';
	import { api, type CheckMeta, type CheckRun, type TimelineBucket } from '$lib/api';
	// Same encoding as the desktop timeline: color is the worst status in the
	// bucket, fill height is how much of it was at that status. Shared rather
	// than reimplemented so the two surfaces cannot drift into disagreeing
	// about what a cell means — see $lib/timelineFill.
	import { STATUS_BG, cellFill, cellRatioText } from '$lib/timelineFill';
	import { fetchNewest, mergeNewest } from '$lib/timelineRefresh';
	import { prettyCheckLabel, stageLabel, productCategory, PRODUCT_CATEGORY_ORDER, PRODUCT_CATEGORY_LABEL, ALL_STAGES } from '$lib/format';
	import { isBackendStage, BACKEND_STAGE_OF } from '$lib/format';
	import MobileDrillDown from '$lib/components/mobile/MobileDrillDown.svelte';
	import LazyImage from '$lib/components/LazyImage.svelte';
	import { url as apiUrl } from '$lib/origin';

	// Pull the captured-PNG source out of a check_run payload. L4 image-
	// quality checks set `payload.source` (legacy: `image_source`). Other
	// checks don't carry imagery so this returns null and the caller skips
	// rendering. Mirror of HistoryDetailModal.capturedImage on desktop —
	// keep the two definitions aligned if the L4 module changes the key.
	function capturedImage(run: any): string | null {
		const src = run?.payload?.source ?? run?.payload?.image_source;
		if (!src) return null;
		return apiUrl(`/api/upstream/image_by_source.png?source=${encodeURIComponent(src)}`);
	}

	type Bucket = '1m' | '5m' | '15m' | '1h';
	const BUCKETS: { key: Bucket; label: string; pageLimit: number; seconds: number }[] = [
		{ key: '1m',  label: '1m',  pageLimit: 30, seconds: 60 },
		{ key: '5m',  label: '5m',  pageLimit: 60, seconds: 300 },
		{ key: '15m', label: '15m', pageLimit: 60, seconds: 900 },
		{ key: '1h',  label: '1h',  pageLimit: 48, seconds: 3600 }
	];

	type SubTab = 'connectivity' | 'products' | 'radar' | 'servers';
	const SUBTABS: { key: SubTab; label: string; stages: string[] }[] = [
		{ key: 'connectivity', label: 'Connectivity', stages: ['L0'] },
		{ key: 'products',     label: 'Products',     stages: ['L1', 'LB1'] },
		{ key: 'radar',        label: 'Radar',        stages: ['L2', 'LB2', 'LB3', 'L3', 'L4-T1T2'] },
		{ key: 'servers',      label: 'Servers',      stages: ['SRV'] }
	];


	// Cell geometry — sized so 14 columns + the time label fit in a
	// 390px viewport without horizontal scroll. Wider columns (Radar
	// tab, ~24 checks) overflow into the inner scroll container.
	const CELL = 20;          // px square
	const GAP  = 2;           // px between cells
	const TIME_W = 56;        // px sticky left time-label
	const LABEL_LINE = 13;    // px line height of a column label
	const LABEL_CHAR = 7.5;   // px per 12px monospace character, rounded up across the fallbacks

	// The tab, step, and Live setting are kept per browser. They are read here,
	// because the effects that save them run before onMount and would write the
	// defaults over the stored choices.
	function stored(key: string): string | null {
		try { return localStorage.getItem(`sentinel.muptime.${key}`); } catch { return null; }
	}
	function store(key: string, value: string): void {
		try { localStorage.setItem(`sentinel.muptime.${key}`, value); } catch { /* storage is off */ }
	}

	let bucket  = $state<Bucket>(BUCKETS.find((b) => b.key === stored('bucket'))?.key ?? '5m');
	let subtab  = $state<SubTab>(SUBTABS.find((t) => t.key === stored('tab'))?.key ?? 'radar');
	let columns = $state<CheckMeta[]>([]);
	let buckets = $state<TimelineBucket[]>([]);

	// Focus mode: when ?check_id=X is set in the URL, render only that
	// check + checks "directly relevant" to it (same target, direct deps,
	// direct reverse-deps). Coarser default grain so the longitudinal
	// pattern is visible. The user clears focus via the banner.
	const focusCheckId = $derived(page.url.searchParams.get('check_id') ?? '');

	// "Directly relevant" set for the focus check. Cap at 8 — investigation
	// rarely needs more, and beyond that the radar tab's horizontal scroll
	// stops being useful.
	function computeRelatedSet(allChecks: CheckMeta[], focusId: string): Set<string> {
		const out = new Set<string>();
		if (!focusId) return out;
		const byId = new Map(allChecks.map((c) => [c.id, c]));
		const focus = byId.get(focusId);
		if (!focus) return out;
		out.add(focus.id);

		// Same-target siblings: same target string across all stages. Captures
		// e.g. layer1.product.comp_ref + layer4.mosaic.comp_ref, or
		// layer2.radar.XSCW + layer4.xband.XSCW.
		if (focus.target) {
			for (const c of allChecks) {
				if (c.target === focus.target) out.add(c.id);
			}
		}

		// Direct deps (upstream — what this check relies on).
		for (const dep of focus.depends_on ?? []) out.add(dep);

		// Direct reverse-deps (downstream — what relies on this check).
		const reverseDeps: string[] = [];
		for (const c of allChecks) {
			if ((c.depends_on ?? []).includes(focus.id)) reverseDeps.push(c.id);
		}
		// Cap: keep focus + upstream first; drop reverse-deps if we're
		// already at the limit.
		const MAX = 8;
		for (const id of reverseDeps) {
			if (out.size >= MAX) break;
			out.add(id);
		}
		return out;
	}

	const relatedIds = $derived(computeRelatedSet(columns, focusCheckId));
	const focusCheck = $derived(columns.find((c) => c.id === focusCheckId) ?? null);
	let olderCursor = $state<string | null>(null);
	let loading = $state(true);
	let loadingMore = $state(false);
	let live = $state(stored('live') !== '0');
	let error = $state<string | null>(null);
	let liveTimer: ReturnType<typeof setInterval> | undefined;

	const cfg = $derived(BUCKETS.find((b) => b.key === bucket)!);
	const tabCfg = $derived(SUBTABS.find((t) => t.key === subtab)!);
	// The Servers tab shows where servers push here, and while it is the stored choice.
	const shownTabs = $derived(
		SUBTABS.filter(
			(t) => t.key !== 'servers' || t.key === subtab || columns.some((c) => c.stage === 'SRV')
		)
	);

	// Column subgroups per subtab. Products → category. Radar → stage.
	// Connectivity → single flat group. When focus mode is on (?check_id),
	// the subtab is ignored and we render the related-set grouped by stage —
	// the related set deliberately crosses tab boundaries (e.g. an L1
	// product check + its L0 origin dep) so cramming it into one subtab
	// would hide the dependency picture.
	type Subgroup = { label: string; cols: CheckMeta[] };
	const subgroups = $derived.by<Subgroup[]>(() => {
		if (focusCheckId && relatedIds.size) {
			const inFocus = columns.filter((c) => relatedIds.has(c.id));
			inFocus.sort((a, b) => a.stage.localeCompare(b.stage) || a.id.localeCompare(b.id));
			const byStage = new Map<string, CheckMeta[]>();
			for (const c of inFocus) {
				if (!byStage.has(c.stage)) byStage.set(c.stage, []);
				byStage.get(c.stage)!.push(c);
			}
			const out: Subgroup[] = [];
			for (const s of ALL_STAGES) {
				const cols = byStage.get(s);
				if (cols?.length) out.push({ label: stageLabel(s), cols });
			}
			return out;
		}

		const inTab = columns.filter((c) => tabCfg.stages.includes(c.stage));
		// Order by TARGET first, not by id. Sorting by id clusters every
		// `layer1.backend.*` column before every `layer1.product.*` one, which
		// puts the two readings of one product at opposite ends of the group --
		// the same "far from each other" complaint that produced the paired
		// desktop rails. By target they land side by side, radarca first within
		// a target, matching the timeline's primary-then-secondary order.
		inTab.sort((a, b) =>
			(a.target || '').localeCompare(b.target || '')
			|| Number(isBackendStage(a.stage)) - Number(isBackendStage(b.stage))
			|| a.id.localeCompare(b.id));

		if (subtab === 'connectivity') {
			return inTab.length ? [{ label: 'Connectivity', cols: inTab }] : [];
		}
		if (subtab === 'servers') {
			const byNumber = new Intl.Collator('en', { numeric: true });
			const cols = [...inTab].sort((a, b) => byNumber.compare(a.target, b.target));
			return cols.length ? [{ label: 'Servers', cols }] : [];
		}
		if (subtab === 'products') {
			const byCat: Record<string, CheckMeta[]> = {};
			for (const cat of PRODUCT_CATEGORY_ORDER) byCat[cat] = [];
			for (const c of inTab) byCat[productCategory(c.target)].push(c);
			return PRODUCT_CATEGORY_ORDER
				.map((cat) => ({ label: PRODUCT_CATEGORY_LABEL[cat], cols: byCat[cat] }))
				.filter((sg) => sg.cols.length > 0);
		}
		// radar: group by stage, except that a backend stage gets no group of
		// its own -- it folds into the stage it mirrors, so LB2's columns sit
		// beside their L2 counterparts rather than in a separate block further
		// along a grid the user scrolls sideways.
		const byStage = new Map<string, CheckMeta[]>();
		for (const c of inTab) {
			const key = isBackendStage(c.stage) ? (mirrorOf(c.stage) ?? c.stage) : c.stage;
			if (!byStage.has(key)) byStage.set(key, []);
			byStage.get(key)!.push(c);
		}
		const out: Subgroup[] = [];
		// 'LB2' stays listed, last, for a profile that registers it with no L2
		// to fold into -- XQPI, where it is the only radar group there is.
		//
		// 'LB3' is listed on its own rather than folded: isBackendStage() is
		// driven by BACKEND_STAGE_OF, which pairs LB1<-L1 and LB2<-L2, and LB3
		// has no radarca counterpart to mirror. It measures the processing
		// BETWEEN arrival and publication, which radarca does not observe at
		// all, so there is nothing to fold it into and it must not inherit a
		// mirror it does not have.
		for (const s of ['L2', 'L3', 'L4-T1T2', 'LB2', 'LB3']) {
			const cols = byStage.get(s);
			if (cols?.length) out.push({ label: stageLabel(s), cols });
		}
		return out;
	});

	const flatCols = $derived(subgroups.flatMap((g) => g.cols));
	const colCount = $derived(flatCols.length);

	// Height of each column's label once turned 45 degrees, which is also how
	// far it leans out to the right.
	const labelSpans = $derived(
		flatCols.map((c) =>
			Math.ceil((shortLabel(c).length * LABEL_CHAR + LABEL_LINE) * Math.SQRT1_2))
	);
	const labelRowH = $derived(Math.max(0, ...labelSpans) + 4);

	// Grid total width: time column + cells + gaps + subgroup dividers, plus
	// room for the last label. 6px divider after each subgroup except the last.
	const gridW = $derived(
		TIME_W + GAP +
		flatCols.length * (CELL + GAP) +
		Math.max(0, subgroups.length - 1) * 6 +
		Math.max(0, (labelSpans.at(-1) ?? 0) - CELL / 2)
	);

	const cellKey = (c: CheckMeta) => `${c.id}|${c.target}`;
	// Which primary stage a backend stage mirrors -- the inverse of
	// BACKEND_STAGE_OF, so LB2 folds into L2.
	function mirrorOf(backendStage: string): string | null {
		for (const [primary, bk] of Object.entries(BACKEND_STAGE_OF)) {
			if (bk === backendStage) return primary;
		}
		return null;
	}

	// Targets carrying a reading from BOTH sources in the current tab. Only
	// these need a tag: a lone column is unambiguous, and the longest label
	// sets the height of the whole header.
	const pairedTargets = $derived.by(() => {
		const rc = new Set<string>();
		const bk = new Set<string>();
		for (const c of flatCols) (isBackendStage(c.stage) ? bk : rc).add(c.target);
		return new Set([...bk].filter((t) => rc.has(t)));
	});

	function shortLabel(c: CheckMeta): string {
		// Compact column header. Strip prefixes, drop underscores.
		const t = c.target || c.id.split('.').pop() || c.id;
		const base = t.replace(/_/g, ' ');
		// Without this a paired target renders two IDENTICAL headers side by
		// side, with nothing saying which column read which tree. Joined with
		// the same non-breaking space the label already uses, so the tag
		// cannot wrap away from the name it belongs to.
		if (!pairedTargets.has(c.target)) return base;
		const tag = isBackendStage(c.stage) ? (c.source_tag ?? 'BK') : 'RC';
		return `${base} ${tag}`;
	}

	// Cancels the grid's requests when the step changes or the page closes, so
	// the server stops queries whose answer nobody will see.
	let view = new AbortController();
	let refreshing = false;

	async function loadInitial() {
		view.abort();
		view = new AbortController();
		const { signal } = view;
		loading = true;
		loadingMore = false;
		error = null;
		try {
			const [cks, page] = await Promise.all([
				api.checks(),
				api.timeline(bucket, cfg.pageLimit, signal)
			]);
			if (signal.aborted) return;
			columns = cks;
			buckets = page.buckets;
			olderCursor = page.older_cursor;
		} catch (e) {
			if (!signal.aborted) error = (e as Error).message;
		} finally {
			if (!signal.aborted) loading = false;
		}
	}

	async function loadMore() {
		if (loadingMore || !olderCursor) return;
		const { signal } = view;
		loadingMore = true;
		try {
			const page = await api.timeline(bucket, cfg.pageLimit, signal, olderCursor);
			if (signal.aborted) return;
			let merged = [...buckets, ...page.buckets];
			if (merged.length > 240) merged = merged.slice(0, 240);
			buckets = merged;
			olderCursor = page.older_cursor;
		} catch (e) {
			if (!signal.aborted) error = (e as Error).message;
		} finally {
			if (!signal.aborted) loadingMore = false;
		}
	}

	async function tickLive() {
		if (!live || loading || refreshing) return;
		const { signal } = view;
		const grain = bucket;
		refreshing = true;
		try {
			const page = buckets.length
				? await fetchNewest(buckets[0].ts, cfg.pageLimit, (n) => api.timeline(grain, n, signal))
				: null;
			if (signal.aborted) return;
			if (page) buckets = mergeNewest(buckets, page.buckets);
			else void loadInitial();
		} catch {
			/* the next tick tries again */
		} finally {
			refreshing = false;
		}
	}

	function setBucket(b: Bucket) {
		if (b === bucket) return;
		bucket = b;
		buckets = [];
		olderCursor = null;
		untrack(() => loadInitial());
	}

	$effect(() => store('tab', subtab));
	$effect(() => store('live', live ? '1' : '0'));
	// Focus mode picks its own step below, which is not the user's choice.
	$effect(() => { if (!focusCheckId) store('bucket', bucket); });

	// When focus mode toggles on, coarsen the grain so a week of context
	// fits in one screen of rows. When it toggles off, restore the prior
	// grain.
	let priorBucket: Bucket | null = null;
	$effect(() => {
		const fid = focusCheckId; // reactive read
		if (fid && bucket !== '1h') {
			priorBucket = bucket;
			bucket = '1h';
			buckets = [];
			olderCursor = null;
			untrack(() => loadInitial());
		} else if (!fid && priorBucket) {
			bucket = priorBucket;
			priorBucket = null;
			buckets = [];
			olderCursor = null;
			untrack(() => loadInitial());
		}
	});

	let visHandler: (() => void) | undefined;
	onMount(() => {
		loadInitial();
		liveTimer = setInterval(tickLive, 30_000);
		visHandler = () => {
			if (document.hidden) {
				if (liveTimer) { clearInterval(liveTimer); liveTimer = undefined; }
			} else if (live && !liveTimer) {
				liveTimer = setInterval(tickLive, 30_000);
				tickLive();
			}
		};
		document.addEventListener('visibilitychange', visHandler);
	});
	onDestroy(() => {
		view.abort();
		if (liveTimer) clearInterval(liveTimer);
		if (visHandler) document.removeEventListener('visibilitychange', visHandler);
	});

	// Buckets come newest-first from the API — render in that order so
	// the most recent activity sits at the top of the page.
	const rows = $derived(buckets);

	// Day-change separators between adjacent rows. We compare each row's
	// UTC date against the previous row's; the topmost row gets its date
	// label up front regardless.
	function dayLabel(iso: string): string {
		const d = new Date(iso);
		const today = new Date();
		const todayKey = today.toISOString().slice(0, 10);
		const yKey = new Date(Date.now() - 86400_000).toISOString().slice(0, 10);
		const k = iso.slice(0, 10);
		if (k === todayKey) return 'Today';
		if (k === yKey) return 'Yesterday';
		return d.toLocaleDateString(undefined, {
			weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC'
		});
	}
	function bucketTime(iso: string): string {
		return iso.slice(11, 16);
	}
	function sameDay(a: string, b: string): boolean {
		return a.slice(0, 10) === b.slice(0, 10);
	}

	// Drill-down state.
	let detailOpen   = $state(false);
	let detailCol    = $state<CheckMeta | null>(null);
	let detailTs     = $state<string>('');
	let detailRuns   = $state<CheckRun[]>([]);
	let detailLoading = $state(false);
	let detailError  = $state<string | null>(null);
	let detailToken  = 0;

	async function openDetail(b: TimelineBucket, col: CheckMeta) {
		const my = ++detailToken;
		detailCol = col;
		detailTs = b.ts;
		detailRuns = [];
		detailError = null;
		detailLoading = true;
		detailOpen = true;
		try {
			const start = new Date(b.ts).getTime();
			const end = start + cfg.seconds * 1000;
			const runs = await api.historyRuns(
				col.id, col.target,
				new Date(start).toISOString(),
				new Date(end).toISOString(),
				30
			);
			if (my !== detailToken) return;
			detailRuns = runs;
		} catch (e) {
			if (my !== detailToken) return;
			detailError = (e as Error).message;
		} finally {
			if (my === detailToken) detailLoading = false;
		}
	}

	// Drilldown nav: from an Uptime cell, the two "broader" views the user
	// might want are Timeline (when did alarms fire for this check?) and
	// History (raw runs ±2h around this bucket — wider than the bucket the
	// drilldown already lists).
	async function showInHistory() {
		if (!detailCol) return;
		const t = new Date(detailTs).getTime();
		const qs = new URLSearchParams({
			tab:      'checks',
			check_id: detailCol.id,
			target:   detailCol.target ?? '',
			since:    new Date(t - 2 * 3600_000).toISOString(),
			until:    new Date(t + 2 * 3600_000).toISOString()
		});
		detailOpen = false;
		await goto(`/m/history?${qs}`);
	}
	async function showInTimeline() {
		if (!detailCol) return;
		const qs = new URLSearchParams({
			check_id: detailCol.id,
			target:   detailCol.target ?? '',
			stage:    detailCol.stage ?? ''
		});
		detailOpen = false;
		await goto(`/m/timeline?${qs}`);
	}

	function detailCellStatus(): string {
		if (!detailCol) return 'skip';
		const b = buckets.find((b) => b.ts === detailTs);
		if (!b) return 'skip';
		return b.cells[cellKey(detailCol)]?.status ?? 'skip';
	}
</script>

<div class="flex h-full flex-col overflow-hidden">
	<!-- HEADER (fixed top, scrolls grid below) -->
	<header class="shrink-0 border-b border-[var(--color-border)] bg-[var(--color-surface)] px-3 py-2">
		<div class="flex items-center justify-between gap-2">
			<h1 class="text-[15px] font-semibold tracking-wide text-[var(--color-bright)]">Uptime</h1>
			<label class="flex items-center gap-1 text-[12px] uppercase tracking-wider text-[var(--color-muted)]">
				<input type="checkbox" bind:checked={live} class="accent-[var(--color-ok)] h-3.5 w-3.5" />
				<span class="text-[var(--color-default)]">Live</span>
			</label>
		</div>

		<!-- Focus banner replaces the subtab strip when a single check is in
		     focus — the related-set deliberately spans stages so subtab
		     filtering would just hide what the user is investigating. -->
		{#if focusCheckId}
			<div class="mt-2 flex items-center gap-2 rounded-md border border-[var(--color-info)]/40 bg-[var(--color-info)]/10 px-2.5 py-1.5 text-[12px]">
				<svg viewBox="0 0 24 24" class="h-3.5 w-3.5 shrink-0" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
					<circle cx="11" cy="11" r="7" />
					<line x1="20" y1="20" x2="16.65" y2="16.65" />
				</svg>
				<div class="min-w-0 flex-1 leading-tight">
					<div class="truncate text-[var(--color-bright)]">
						Focused on {focusCheck ? prettyCheckLabel(focusCheck.id, focusCheck.target) : focusCheckId}
					</div>
					<div class="text-[12px] num text-[var(--color-faint)]">
						{relatedIds.size} check{relatedIds.size === 1 ? '' : 's'} · 1h grain · related: same target + deps
					</div>
				</div>
				<a href="/m/uptime" class="shrink-0 rounded-md border border-[var(--color-info)]/60 px-2 py-1 text-[12px] uppercase tracking-wider text-[var(--color-info)] active:text-[var(--color-bright)]">× clear</a>
			</div>
		{:else}
			<!-- Subtab chip strip -->
			<div class="mt-2 flex gap-1">
				{#each shownTabs as t}
					<button type="button" onclick={() => (subtab = t.key)}
						class="flex-1 rounded-md border px-2 py-1.5 text-[12px] uppercase tracking-wider {subtab === t.key
							? 'border-[var(--color-ok)] bg-[var(--color-ok)]/15 text-[var(--color-bright)]'
							: 'border-[var(--color-border-strong)] text-[var(--color-muted)] active:bg-[var(--color-elevated)]/60'}"
						style="-webkit-tap-highlight-color: transparent; min-height: 36px;"
					>
						{t.label}
					</button>
				{/each}
			</div>
		{/if}

		<!-- Grain chip strip -->
		<div class="mt-2 flex items-center gap-1 text-[12px]">
			<span class="mr-1 text-[12px] uppercase tracking-wider text-[var(--color-muted)]">grain</span>
			{#each BUCKETS as b}
				<button type="button" onclick={() => setBucket(b.key)}
					class="rounded-md border px-2.5 py-1 num {bucket === b.key
						? 'border-[var(--color-ok)] bg-[var(--color-ok)]/15 text-[var(--color-bright)]'
						: 'border-[var(--color-border-strong)] text-[var(--color-muted)] active:bg-[var(--color-elevated)]/60'}"
					style="-webkit-tap-highlight-color: transparent;"
				>
					{b.label}
				</button>
			{/each}
			<span class="ml-auto text-[12px] uppercase tracking-wider text-[var(--color-faint)] num">{buckets.length} rows · {colCount} checks · UTC</span>
		</div>
	</header>

	<!-- GRID -->
	{#if loading}
		<div class="flex-1 px-4 py-8 text-[12px] text-[var(--color-muted)]">loading…</div>
	{:else if error}
		<div class="m-3 rounded-sm border border-[var(--color-fail)]/40 bg-[var(--color-fail)]/10 px-3 py-2 text-[12px] text-[var(--color-fail)]">{error}</div>
	{:else if colCount === 0}
		<div class="flex-1 px-4 py-8 text-center text-[12px] text-[var(--color-muted)]">No checks in this tab.</div>
	{:else}
		<div class="grid-wrap flex-1 overflow-auto">
			<div class="inline-block min-w-full" style="width: {gridW}px;">
				<!-- COLUMN HEADER (sticky top) -->
				<div class="col-head sticky top-0 z-10 border-b border-[var(--color-border)] bg-[var(--color-surface)]">
					<!-- Subgroup labels row -->
					<div class="flex items-end" style="height: 18px;">
						<div style="width: {TIME_W + GAP}px;" class="shrink-0"></div>
						{#each subgroups as sg, gi}
							<div
								class="text-[12px] uppercase tracking-[0.14em] text-[var(--color-muted)] truncate px-1 num"
								style="width: {sg.cols.length * (CELL + GAP)}px; min-width: {sg.cols.length * (CELL + GAP)}px;"
							>{sg.label}</div>
							{#if gi < subgroups.length - 1}
								<div class="shrink-0" style="width: 6px;"></div>
							{/if}
						{/each}
					</div>
					<!-- Per-check column labels -->
					<div class="flex items-end pb-1" style="height: {labelRowH}px;">
						<div style="width: {TIME_W + GAP}px;" class="shrink-0"></div>
						{#each subgroups as sg, gi}
							{#each sg.cols as col}
								<div
									class="relative shrink-0"
									style="width: {CELL + GAP}px;"
									title={prettyCheckLabel(col.id, col.target)}
								>
									<span
										class="num absolute bottom-0 origin-bottom-left -rotate-45 whitespace-nowrap text-[12px] text-[var(--color-default)]"
										style="left: {CELL / 2 + 4}px; line-height: {LABEL_LINE}px;"
									>{shortLabel(col)}</span>
								</div>
							{/each}
							{#if gi < subgroups.length - 1}
								<div class="shrink-0" style="width: 6px;"></div>
							{/if}
						{/each}
					</div>
				</div>

				<!-- BODY ROWS -->
				{#each rows as b, ri (b.ts)}
					{#if ri === 0 || !sameDay(b.ts, rows[ri - 1].ts)}
						<!-- Day separator. position: sticky; left: 0 pins it to
						     the viewport's left edge so the label stays visible
						     even when the user has scrolled the grid horizontally
						     (radar tab has more columns than fit on a phone). -->
						<div class="day-sep border-b border-[var(--color-border)]/50 bg-[var(--color-canvas)]/85 py-1">
							<span class="day-sep-text px-3 text-[12px] uppercase tracking-[0.16em] text-[var(--color-muted)]">
								{dayLabel(b.ts)}
							</span>
						</div>
					{/if}
					<div class="flex items-center" style="height: {CELL + GAP}px;">
						<div
							class="num text-[12px] text-[var(--color-faint)] tabular-nums shrink-0 text-right pr-1"
							style="width: {TIME_W}px;"
						>
							{bucketTime(b.ts)}
						</div>
						<div class="shrink-0" style="width: {GAP}px;"></div>
						{#each subgroups as sg, gi}
							{#each sg.cols as col}
								{@const cell = b.cells[cellKey(col)]}
								{@const isUpstream = cell?.reason === 'upstream_unhealthy' || cell?.reason === 'upstream_api'}
								<button
									type="button"
									onclick={() => openDetail(b, col)}
									aria-label="{prettyCheckLabel(col.id, col.target)} at {b.ts.slice(11,16)}Z: {cell?.status ?? 'no data'}{cell ? ', ' + cellRatioText(cell) : ''}{isUpstream ? ' (cascade from upstream)' : ''}"
									class="shrink-0 rounded-[3px] border border-[var(--color-border)]/30 active:opacity-70 relative"
									style="
										width: {CELL}px; height: {CELL}px;
										margin-right: {GAP}px;
										background: {cell ? cellFill(cell, cell.status, CELL) : 'transparent'};
										-webkit-tap-highlight-color: transparent;
									"
									title={cell ? `${prettyCheckLabel(col.id, col.target)} — ${cellRatioText(cell)}${isUpstream ? ' (cascade from upstream)' : ''}` : prettyCheckLabel(col.id, col.target)}
								>
									{#if isUpstream}
										<!-- Up-arrow badge marks cells whose runs were cascade-
										     demoted to skip because an upstream was unhealthy.
										     Lets operators distinguish "skipped because something
										     ELSE failed" from "intrinsically skipped" at a glance. -->
										<span
											class="pointer-events-none absolute inset-0 flex items-center justify-center text-[12px] font-bold leading-none text-[var(--color-canvas)]"
											aria-hidden="true"
										>↑</span>
									{/if}
								</button>
							{/each}
							{#if gi < subgroups.length - 1}
								<div class="shrink-0 self-stretch" style="width: 6px; background: linear-gradient(to right, transparent, var(--color-border) 50%, transparent);"></div>
							{/if}
						{/each}
					</div>
				{/each}

				<!-- LOAD OLDER -->
				{#if olderCursor}
					<div class="border-t border-[var(--color-border)] px-3 py-3">
						<button type="button" onclick={loadMore} disabled={loadingMore}
							class="w-full rounded-md border border-[var(--color-border-strong)] bg-[var(--color-elevated)]/30 px-3 py-2 text-[12px] uppercase tracking-wider text-[var(--color-default)] active:bg-[var(--color-elevated)]/60 disabled:opacity-50"
							style="-webkit-tap-highlight-color: transparent;"
						>
							{loadingMore ? 'loading…' : 'load older'}
						</button>
					</div>
				{:else}
					<div class="px-3 py-3 text-center text-[12px] text-[var(--color-faint)] italic">— end of history —</div>
				{/if}
			</div>
		</div>
	{/if}
</div>

<MobileDrillDown
	bind:open={detailOpen}
	title={detailCol ? prettyCheckLabel(detailCol.id, detailCol.target) : ''}
	subtitle={detailCol?.id ?? ''}
	stage={detailCol?.stage ?? ''}
	status={detailCellStatus()}
>
	{#if detailCol}
		<dl class="grid grid-cols-[max-content_1fr] gap-x-3 gap-y-1.5 text-[12px] num">
			<dt class="text-[12px] uppercase tracking-wider text-[var(--color-muted)]">Bucket</dt>
			<dd class="text-[var(--color-default)]">{detailTs.slice(0,19).replace('T',' ')} UTC ({cfg.label})</dd>
			<dt class="text-[12px] uppercase tracking-wider text-[var(--color-muted)]">Target</dt>
			<dd class="text-[var(--color-default)]">{detailCol.target || '—'}</dd>
			<dt class="text-[12px] uppercase tracking-wider text-[var(--color-muted)]">Stage</dt>
			<dd class="text-[var(--color-default)]">{stageLabel(detailCol.stage)}</dd>
		</dl>

		<!-- Captured image (L4 image-quality checks only — most runs have no
		     payload.source and this section silently drops out). Show the
		     most recent run with an image; runs are pre-sorted newest-first
		     by the historyRuns endpoint. -->
		{#each (() => { const r = detailRuns.find(capturedImage); return r ? [r] : []; })() as imgRun}
			<section class="mt-4">
				<div class="mb-1 flex items-baseline justify-between text-[12px] uppercase tracking-wider text-[var(--color-muted)]">
					<span>Captured image</span>
					<span class="num text-[var(--color-faint)] normal-case">{imgRun.finished_at.slice(11,19)}Z</span>
				</div>
				<div class="overflow-hidden rounded-sm border border-[var(--color-border)] bg-black">
					<LazyImage src={capturedImage(imgRun) ?? ''} alt="captured radar scan" minHeight={200} />
				</div>
			</section>
		{/each}

		<section class="mt-4">
			<div class="mb-1 text-[12px] uppercase tracking-wider text-[var(--color-muted)]">Runs in this bucket</div>
			{#if detailLoading}
				<div class="text-[12px] text-[var(--color-muted)]">loading…</div>
			{:else if detailError}
				<div class="rounded-sm border border-[var(--color-fail)]/40 bg-[var(--color-fail)]/10 px-3 py-2 text-[12px] text-[var(--color-fail)]">{detailError}</div>
			{:else if detailRuns.length === 0}
				<div class="text-[12px] text-[var(--color-faint)] italic">No runs recorded.</div>
			{:else}
				<ul class="divide-y divide-[var(--color-border)]/60 rounded-sm border border-[var(--color-border)]">
					{#each detailRuns as r}
						<li class="flex items-baseline gap-2 px-2 py-1.5">
							<span class="num shrink-0 text-[12px] text-[var(--color-faint)]">{r.finished_at.slice(11,19)}Z</span>
							<span class="num shrink-0 text-[12px] uppercase tracking-wider"
								style="color: {STATUS_BG[r.status] ?? 'var(--color-muted)'};">
								{r.status}
							</span>
							<span class="truncate text-[12px] num text-[var(--color-default)]" title={r.summary}>{r.summary}</span>
						</li>
					{/each}
				</ul>
			{/if}
		</section>

		<div class="mt-5 grid grid-cols-2 gap-2">
			<button type="button" onclick={showInTimeline}
				class="rounded-md border border-[var(--color-border-strong)] bg-[var(--color-elevated)]/30 px-3 py-2.5 text-center text-[12px] uppercase tracking-wider text-[var(--color-bright)] active:bg-[var(--color-elevated)]/60"
				style="-webkit-tap-highlight-color: transparent;"
			>Show in Timeline</button>
			<button type="button" onclick={showInHistory}
				class="rounded-md border border-[var(--color-border-strong)] bg-[var(--color-elevated)]/30 px-3 py-2.5 text-center text-[12px] uppercase tracking-wider text-[var(--color-bright)] active:bg-[var(--color-elevated)]/60"
				style="-webkit-tap-highlight-color: transparent;"
			>Show in History</button>
		</div>
	{/if}
</MobileDrillDown>

<style>
	/* Hide scrollbars on the grid container — touch-driven scroll on mobile,
	   and the visible scrollbar is more visual noise than affordance on a
	   colored grid. */
	.grid-wrap {
		-webkit-overflow-scrolling: touch;
		scrollbar-width: thin;
	}
	.grid-wrap::-webkit-scrollbar {
		height: 4px; width: 4px;
	}
	/* A phone on its side has less room than the column header takes, so a
	   sticky one would cover all of the rows. */
	@media (max-height: 480px) {
		.col-head {
			position: static;
		}
	}
	/* Day separator: the inner grid container is wider than the viewport
	   (horizontal scroll), so a normal full-width div would render its left
	   padding inside the grid's x=0 — which on iOS Safari occasionally
	   clips the leading glyph due to letter-spacing kerning. Pin the inner
	   text span to the viewport's left edge via position: sticky so the
	   label tracks horizontal scroll instead of drifting off-screen. */
	.day-sep {
		position: relative;
		width: 100%;
	}
	.day-sep-text {
		position: sticky;
		left: 0;
		display: inline-block;
	}
</style>
