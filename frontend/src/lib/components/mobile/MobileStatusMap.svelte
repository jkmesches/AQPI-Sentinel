<script lang="ts">
	/** Mobile status map.
	 *
	 *  Shows the X-band radar network with status-colored icons (red center
	 *  + yellow halo for ghost-up; full red for hard down). Now also carries
	 *  a compact composite picker + playback strip so the operator can scrub
	 *  through historical radar imagery on phone without bouncing to the
	 *  desktop view. Default composite: Reflectivity, matching desktop
	 *  (2026-05-18 review).
	 */
	import { onMount, onDestroy } from 'svelte';
	import { sentinel } from '$lib/stores/state.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import { PALETTE, verdictColors } from '$lib/palette';
	import { url as apiUrl } from '$lib/origin';
	import { resolveHomeView, type HomeView } from '$lib/site';
	import { buildSharedTimeline } from '$lib/radarTimeline';
	import { radarStatusByTarget, radarStatusOf } from '$lib/radarStatus';
	import { frameExtent } from '$lib/radarGeo';

	import { basemapUrl, tuneBasemap } from '$lib/map/basemap';

	interface RadarMeta {
		id: string; lat: number; lon: number; range_m: number;
		frame_half_m?: number; kind: string; name: string;
	}
	import {
		compositeImagePath, compositeKey, compositeStepsPath, extentCorners, scanImagePath,
		type ImageCorners
	} from '$lib/map/frames';
	import { loadOrder, type FrameRef } from '$lib/map/frameStore';
	import { remainingDwell } from '$lib/map/playback';
	interface Step {
		i: number; ts: string | null; imageName: string;
		day: string; date: string; time: string; frame?: string | null;
	}

	// Same regional extent the desktop composite uses for X-band + forecast
	// products. Source of truth: backend/checks/imaging.py.
	const EXTENT_LARGE = { west: -124.005, east: -121.195, south: 36.5, north: 39.505 };

	// $state because it is a bind:this target — Svelte 5 warns otherwise, and
	// the non-reactive form would silently stop working if anything ever came
	// to depend on the element being swapped.
	let mapDiv: HTMLDivElement | undefined = $state();
	let map: any = null;
	let maplibregl: any = null;
	let frames: typeof import('$lib/map/browserFrames') | null = null;
	// Tapping a radar pin should do what tapping its row in the list does —
	// open that radar's drilldown. The mobile map has no per-radar image
	// overlays (it shows status pins plus one composite raster), so the
	// desktop's toggle-overlay behavior would be invisible here.
	// Tapping a radar toggles its overlay, mirroring desktop. Multiple radars
	// can be active at once. Showing any radar hides the composite: the two
	// draw over the same ground and a regional composite on top of a
	// single-radar sweep is unreadable on a phone screen.
	let activeRadars = $state<string[]>([]);
	const radarsActive = $derived(activeRadars.length > 0);

	/** One picture on the map: the composite, or a radar's scan. */
	interface Overlay { id: string; ref: FrameRef; coordinates: ImageCorners; opacity: number }

	/** The frame each overlay's source was given last, by overlay id. */
	const _applied = new Map<string, string>();

	const srcId = (id: string) => `${id}-src`;
	const layerId = (id: string) => `${id}-layer`;
	const slotOf = (id: string) => `phone:${id}`;

	/** The pictures the map shows at one step. */
	function overlaysAt(i: number): Overlay[] {
		const s = steps[i];
		if (!s) return [];
		// Radars win: their sweeps and the regional composite overlap the
		// same ground, and stacking them is unreadable on a phone.
		if (radarsActive) {
			return activeRadars.flatMap((id) => {
				const r = radars.find((x) => x.id === id);
				if (!r) return [];
				const key = scanImagePath({ radar: id, moment: 'Reflectivity', time: s.ts });
				return [{ id: `radar-img-${id}`, ref: { key, url: apiUrl(key) },
					coordinates: extentCorners(frameExtent(r)), opacity: 0.82 }];
			});
		}
		if (composite === 'none' || stepsFor !== composite) return [];
		const frame = { product: composite, step: i, ts: s.ts };
		return [{ id: 'comp',
			ref: { key: compositeKey(frame, s.frame), url: apiUrl(compositeImagePath(frame)) },
			coordinates: extentCorners(EXTENT_LARGE), opacity: 0.78 }];
	}

	function toggleRadar(id: string) {
		activeRadars = activeRadars.includes(id)
			? activeRadars.filter((x) => x !== id)
			: [...activeRadars, id];
		if (map?.getSource('radars')) (map.getSource('radars') as any).setData(geo());
		// Selecting the first radar (or clearing the last) swaps what drives
		// the scrubber between radar frames and composite steps.
		void refreshForSelection();
	}

	async function refreshForSelection() {
		await loadSteps();
		await syncFrame();
	}

	/** Take one picture off the map. */
	function removeOverlay(id: string): void {
		if (map.getLayer(layerId(id))) map.removeLayer(layerId(id));
		if (map.getSource(srcId(id))) map.removeSource(srcId(id));
		_applied.delete(id);
		frames?.frameStore().release(slotOf(id));
	}

	/** Put one loaded picture on the map, in place of its last. */
	function putOverlay(o: Overlay): void {
		if (!frames) return;
		frames.frameStore().show(slotOf(o.id), o.ref.key);
		if (_applied.get(o.id) === o.ref.key) return;
		_applied.set(o.id, o.ref.key);
		const image = { url: frames.sourceUrl(o.ref), coordinates: o.coordinates };
		const src = map.getSource(srcId(o.id));
		if (src) {
			src.updateImage(image);
			return;
		}
		map.addSource(srcId(o.id), { type: 'image', ...image });
		// Below the halo so the status pins stay readable on top.
		map.addLayer({
			id: layerId(o.id), type: 'raster', source: srcId(o.id),
			paint: { 'raster-opacity': o.opacity, 'raster-fade-duration': 0 }
		}, map.getLayer('radar-halo') ? 'radar-halo' : undefined);
	}

	/** How many frames around the one shown are loaded while nothing plays. */
	const NEAR_FRAMES = 3;

	/** Load the coming frames ahead: the whole loop while it plays, else the nearest. */
	function planFrames(): void {
		const order = loadOrder(stepIdx, steps.length, playing);
		frames?.frameStore().plan(slotOf('plan'),
			(playing ? order : order.slice(0, NEAR_FRAMES))
				.flatMap((i) => overlaysAt(i).map((o) => o.ref)));
	}

	let _frameToken = 0;
	/**
	 * Show the current step, every picture of it at once.
	 *
	 * A picture that will not load is taken off the map, since the last
	 * step's would be a wrong map under this step's time. Playback passes
	 * over a step with none at all.
	 */
	async function syncFrame(): Promise<void> {
		const token = ++_frameToken;
		if (!mapAlive() || !styleReady || !frames) return;
		const store = frames.frameStore();
		const at = steps[stepIdx]?.ts ?? null;
		const wanted = overlaysAt(stepIdx);
		planFrames();
		const loads = await Promise.allSettled(
			wanted.map((o) => store.request(slotOf(o.id), o.ref)));
		if (token !== _frameToken || !mapAlive()) return;
		const ready = wanted.filter((_, i) => loads[i].status === 'fulfilled');
		if (playing && ready.length === 0) return;
		try {
			const keep = new Set(ready.map((o) => o.id));
			for (const id of [..._applied.keys()]) if (!keep.has(id)) removeOverlay(id);
			for (const o of ready) putOverlay(o);
		} catch {
			// The style went away between the alive check and the change, so
			// later calls have to stop early.
			mapDead = true;
			stopPlay();
			return;
		}
		shownTs = at;
	}

	let radars = $state<RadarMeta[]>([]);
	// The mobile map's own tuned Bay Area view, kept as the fallback. Slightly
	// wider than the desktop one because the pane is narrower.
	const FALLBACK_HOME: HomeView = { center: [-122.5, 37.75], zoom: 6.7 };
	let loadError = $state<string | null>(null);
	let styleReady = $state(false);
	// iOS Safari freely drops the WebGL context (backgrounding, memory
	// pressure, leaving the tab too long). After context loss MapLibre's
	// `map.style` becomes undefined and any subsequent .getLayer() throws
	// `TypeError: this.style is undefined`. We listen for the canvas event,
	// flip this flag, and short-circuit every map mutation. A user-visible
	// banner offers a one-tap reload — MapLibre does not reliably recover
	// on its own even after `webglcontextrestored`.
	let mapDead = $state(false);
	function mapAlive(): boolean {
		return !!(map && !mapDead && map.style);
	}

	// --- composite + playback ----------------------------------------------
	type Composite = 'none' | 'qpe_15min' | 'qpe_1hr' | 'precip_rate_radar'
		| 'comp_ref' | 'comp_now'
		| 'fcst_total_precip' | 'fcst_total_precip_cum'
		| 'fcst_precip_rate' | 'fcst_temp';
	const COMPOSITES: { key: Composite; short: string; group: 'r' | 'f' | 'off' }[] = [
		{ key: 'none',                  short: 'Off',         group: 'off' },
		{ key: 'comp_ref',              short: 'Z',           group: 'r' },
		{ key: 'comp_now',              short: 'Ż',           group: 'r' },
		{ key: 'qpe_15min',             short: 'QPE 15m',     group: 'r' },
		{ key: 'qpe_1hr',               short: 'QPE 1h',      group: 'r' },
		{ key: 'precip_rate_radar',     short: 'Rate',        group: 'r' },
		{ key: 'fcst_total_precip',     short: 'F·Precip',    group: 'f' },
		{ key: 'fcst_total_precip_cum', short: 'F·Cum',       group: 'f' },
		{ key: 'fcst_precip_rate',      short: 'F·Rate',      group: 'f' },
		{ key: 'fcst_temp',             short: 'F·Temp',      group: 'f' }
	];
	let composite = $state<Composite>('comp_ref');
	let steps = $state<Step[]>([]);
	let stepIdx = $state(-1);
	/** The composite `steps` lists, or '' when they are radar scans. */
	let stepsFor = '';
	let playing = $state(false);
	let _playLoopId = 0;
	/** The time of the frame on the map. */
	let shownTs = $state<string | null>(null);
	/** The step to mark: while playing the one on the map, else the one chosen. */
	const markedIdx = $derived.by(() => {
		if (!playing) return stepIdx;
		const at = steps.findIndex((s) => s.ts === shownTs);
		return at >= 0 ? at : stepIdx;
	});

	// One verdict per radar, from the rule both maps and the dashboard share.
	//
	// It lived here, inline, and the desktop map kept an older copy that read
	// L2 alone and defaulted to `pass`, which rendered FLOW permanently green
	// on XQPI while this surface reported it correctly. All three now call the
	// one implementation; $lib/radarStatus carries the reasoning this comment
	// used to, including why arrival decides over radarca.
	const statusByRadar = $derived(radarStatusByTarget(sentinel.rollup?.stages));

	function centerColorFor(s: string): string {
		const t = verdictColors(theme.resolved);
		if (s === 'pass') return t.pass;
		if (s === 'warn' || s === 'fail' || s === 'error') return t.fail;
		return t.skip;
	}
	function haloColorFor(s: string): string {
		const t = verdictColors(theme.resolved);
		if (s === 'pass') return t.pass;
		if (s === 'warn') return t.warn;
		if (s === 'fail' || s === 'error') return t.fail;
		return t.skip;
	}

	// Programmatic bearing — northernmost top-left, southernmost bottom-right.
	// Same algorithm as desktop MapView's defaultBearingFromRadars.
	function defaultBearing(rs: RadarMeta[]): number {
		const xb = rs.filter((r) => r.kind === 'xband' || r.kind === 'cband');
		if (xb.length < 2) return 0;
		const north = xb.reduce((a, b) => (a.lat > b.lat ? a : b));
		const south = xb.reduce((a, b) => (a.lat < b.lat ? a : b));
		const midLat = ((north.lat + south.lat) / 2) * Math.PI / 180;
		const east = (north.lon - south.lon) * Math.cos(midLat);
		const ang = Math.atan2(east, north.lat - south.lat) * 180 / Math.PI;
		return ang - (-45);
	}

	function geo() {
		return {
			type: 'FeatureCollection' as const,
			features: radars.map((r) => {
				const s = radarStatusOf(statusByRadar, r.id);
				return {
					type: 'Feature' as const,
					geometry: { type: 'Point' as const, coordinates: [r.lon, r.lat] },
					properties: {
						id: r.id, name: r.name, status: s,
						center_color: centerColorFor(s),
						halo_color:   haloColorFor(s),
						// Drives the selection ring — without visible feedback a
						// tap that toggles an overlay off looks like a dead tap.
						selected: activeRadars.includes(r.id) ? 1 : 0
					}
				};
			})
		};
	}

	function refreshRadars() {
		if (!mapAlive() || !maplibregl) return;
		try {
			const src = map.getSource('radars');
			if (src) { src.setData(geo()); return; }
		} catch { mapDead = true; return; }
		// Touch targets: a radar circle is ~7px, which is far below the ~44px
		// a finger can reliably hit, so query a padded box around the tap
		// rather than requiring a direct hit on the rendered geometry.
		const TAP_PAD = 18;
		map.on('click', (e: maplibregl.MapMouseEvent) => {
			if (!map) return;
			const box: [maplibregl.PointLike, maplibregl.PointLike] = [
				[e.point.x - TAP_PAD, e.point.y - TAP_PAD],
				[e.point.x + TAP_PAD, e.point.y + TAP_PAD]
			];
			const hits = map.queryRenderedFeatures(box, {
				layers: ['radar-circles', 'radar-label', 'radar-halo'].filter((l) => !!map!.getLayer(l))
			});
			const id = hits[0]?.properties?.id as string | undefined;
			if (id) toggleRadar(id);
		});

		map.addSource('radars', { type: 'geojson', data: geo() });
		map.addLayer({
			id: 'radar-halo', type: 'circle', source: 'radars',
			paint: {
				'circle-radius': 11,
				'circle-color': ['get', 'halo_color'],
				'circle-opacity': 0.28,
				'circle-stroke-color': ['get', 'halo_color'],
				'circle-stroke-width': 1.6
			}
		});
		map.addLayer({
			id: 'radar-circles', type: 'circle', source: 'radars',
			paint: {
				// Selected radars grow and take an accent ring. A tap that
				// toggles an overlay needs visible feedback on the pin itself,
				// or turning one OFF reads as an unresponsive tap.
				'circle-radius': ['case', ['==', ['get', 'selected'], 1], 8, 6],
				'circle-color': ['get', 'center_color'],
				'circle-stroke-color': [
					'case', ['==', ['get', 'selected'], 1],
					PALETTE[theme.resolved].accent,
					PALETTE[theme.resolved].canvas
				],
				'circle-stroke-width': ['case', ['==', ['get', 'selected'], 1], 3, 1.5]
			}
		});
		map.addLayer({
			id: 'radar-label', type: 'symbol', source: 'radars',
			layout: {
				'text-field': ['get', 'id'],
				'text-size': 12,
				'text-offset': [0.95, 0.4],
				'text-anchor': 'left',
				'text-font': ['Stadia Regular']
			},
			paint: {
				'text-color': PALETTE[theme.resolved].default,
				'text-halo-color': PALETTE[theme.resolved].canvas,
				'text-halo-width': 1.2
			}
		});
	}

	async function loadSteps() {
		// With radars selected the scrubber follows radar frames, not the
		// composite's — otherwise play/scrub would move a timeline that no
		// longer corresponds to anything on screen.
		if (activeRadars.length > 0) {
			// Shared timebase across every selected radar — see
			// $lib/radarTimeline. Using one radar's frame list left the others
			// permanently approximated.
			const merged = await buildSharedTimeline(activeRadars, 'Reflectivity');
			stepsFor = '';
			if (merged) {
				steps = merged.steps as Step[];
				stepIdx = merged.idx;
			} else {
				steps = []; stepIdx = -1;
			}
			return;
		}
		if (composite === 'none') {
			steps = [];
			stepIdx = -1;
			return;
		}
		const want = composite;
		try {
			const r = await fetch(apiUrl(compositeStepsPath(want)),
				{ signal: AbortSignal.timeout(20_000) });
			if (!r.ok) throw new Error(`HTTP ${r.status}`);
			const j = await r.json();
			if (want !== composite || radarsActive) return;
			steps = (j.steps ?? []) as Step[];
			stepIdx = j.current_idx ?? steps.length - 1;
		} catch {
			if (want !== composite || radarsActive) return;
			steps = []; stepIdx = -1;
		}
		stepsFor = want;
	}

	/** How long each frame holds on a phone, in milliseconds. */
	const DWELL_MS = 800;

	function stopPlay() {
		playing = false;
		_playLoopId++;
	}
	async function runPlayLoop(id: number): Promise<void> {
		// service loop: exits when `playing` goes false or a newer loop starts
		while (playing && id === _playLoopId && steps.length > 0) {
			const started = performance.now();
			stepIdx = (stepIdx + 1) % steps.length;
			await syncFrame();
			if (!playing || id !== _playLoopId) return;
			const left = remainingDwell(started, performance.now(), DWELL_MS);
			await new Promise<void>((resolve) => setTimeout(resolve, left));
		}
	}
	function togglePlay() {
		if (playing) { stopPlay(); planFrames(); return; }
		if (steps.length === 0) return;
		playing = true;
		void runPlayLoop(++_playLoopId);
	}
	function stepPrev() { stopPlay(); if (steps.length) { stepIdx = (stepIdx - 1 + steps.length) % steps.length; syncFrame(); } }
	function stepNext() { stopPlay(); if (steps.length) { stepIdx = (stepIdx + 1) % steps.length; syncFrame(); } }

	// Re-fetch step list whenever composite changes, then render the latest.
	$effect(() => {
		void composite;
		(async () => {
			stopPlay();
			await loadSteps();
			syncFrame();
		})();
	});

	// Re-render the current frame when style/map become ready.
	$effect(() => {
		void styleReady;
		if (styleReady) syncFrame();
	});

	onMount(async () => {
		try {
			const resp = await fetch(apiUrl('/api/radars/meta'));
			if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
			const all = (await resp.json()) as RadarMeta[];
			radars = all.filter((r) => r.kind === 'xband' || r.kind === 'cband');
			// Where this deployment's map opens. Hard-coded Bay Area until now,
			// which put XQPI's only radar 375 km off-screen. Resolved before the
			// map is constructed so it builds at the right camera rather than
			// snapping. See $lib/site.
			const site = await resolveHomeView(FALLBACK_HOME, fetch,
			                                   apiUrl('/api/version'));

			const mod = await import('maplibre-gl');
			maplibregl = (mod as any).default ?? mod;
			await import('maplibre-gl/dist/maplibre-gl.css');
			// After the map library, which it joins the frame store to.
			frames = await import('$lib/map/browserFrames');

			// The theme is fixed here, and a later change shows on the next visit.
			const mapTheme = theme.resolved;
			map = new maplibregl.Map({
				container: mapDiv,
				style: basemapUrl(mapTheme),
				center: site.home.center,
				zoom: site.home.zoom,
				bearing: defaultBearing(radars),
				attributionControl: false,
				dragRotate: false,
				pitchWithRotate: false,
				touchPitch: false,
				cooperativeGestures: false
			});
			map.on('load', () => {
				tuneBasemap(map, mapTheme);
				refreshRadars();
				styleReady = true;
			});
			// Capture WebGL context-loss BEFORE MapLibre's internal handlers
			// run — preventDefault tells the browser we'd accept a restored
			// context, but in practice MapLibre's style is gone either way.
			const canvas = map.getCanvas() as HTMLCanvasElement;
			canvas.addEventListener('webglcontextlost', (ev: Event) => {
				ev.preventDefault();
				mapDead = true;
				stopPlay();
			}, false);
		} catch (e) {
			loadError = (e as Error).message;
		}
	});

	onDestroy(() => {
		stopPlay();
		frames?.frameStore().plan(slotOf('plan'), []);
		for (const id of _applied.keys()) frames?.frameStore().release(slotOf(id));
		map?.remove();
	});

	// Re-paint radar dots when a radar's verdict changes.
	$effect(() => {
		void statusByRadar;
		if (mapAlive() && map.isStyleLoaded()) refreshRadars();
	});

	const stepLabel = $derived(
		markedIdx >= 0 && markedIdx < steps.length
			? `${(steps[markedIdx].time ?? '').slice(0, 5)}  ${steps[markedIdx].date ?? ''}`.trim()
			: ''
	);
	const compLabel = $derived(COMPOSITES.find((c) => c.key === composite)?.short ?? '');
</script>

<div class="overflow-hidden rounded-md border border-[var(--color-border)] bg-[var(--color-surface)]">
	<!-- Composite chip strip — horizontally scrollable so all 10 chips fit
	     without breaking layout on narrow phones. Active chip uses the
	     same OK-tinted treatment as the desktop moment selector. -->
	<div class="flex items-center gap-1 overflow-x-auto border-b border-[var(--color-border)] px-2 py-1.5"
		style="-webkit-overflow-scrolling: touch;">
		{#each COMPOSITES as c}
			{@const sel = composite === c.key}
			<button
				type="button"
				onclick={() => (composite = c.key)}
				class="shrink-0 rounded-md border px-2.5 py-1 text-[12px] num {sel
					? 'border-[var(--color-ok)] bg-[var(--color-ok)]/20 text-[var(--color-bright)] ring-1 ring-inset ring-[var(--color-ok)]/60'
					: 'border-[var(--color-border-strong)] text-[var(--color-muted)] active:bg-[var(--color-elevated)]/60'}"
				style="-webkit-tap-highlight-color: transparent; min-height: 32px;"
				title={c.key}
			>
				{c.short}
			</button>
		{/each}
	</div>

	{#if loadError}
		<div class="px-3 py-4 text-[12px] text-[var(--color-fail)]">map failed: {loadError}</div>
	{:else}
		<div class="relative">
			<div bind:this={mapDiv} class="map-canvas"></div>
			{#if mapDead}
				<!-- WebGL context lost — usually because iOS Safari paused the
				     tab. MapLibre can't recover its style on its own; the
				     cleanest path is a hard reload of the page. -->
				<div class="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-black/60 text-center text-[12px]" style="-webkit-backdrop-filter: blur(4px); backdrop-filter: blur(4px);">
					<div class="text-[var(--color-bright)]">Map paused (graphics context dropped)</div>
					<button type="button" onclick={() => location.reload()}
						class="rounded-md border border-[var(--color-ok)] bg-[var(--color-ok)]/20 px-4 py-2 text-[12px] uppercase tracking-wider text-[var(--color-bright)] active:bg-[var(--color-ok)]/30"
						style="-webkit-tap-highlight-color: transparent;">
						Reload map
					</button>
				</div>
			{/if}
		</div>
	{/if}

	<!-- Playback strip. Always visible when a composite is on. -->
	{#if composite !== 'none'}
		<div class="flex items-center gap-2 border-t border-[var(--color-border)] px-2 py-1.5">
			<button type="button" onclick={stepPrev} disabled={steps.length === 0}
				class="inline-flex h-8 w-8 items-center justify-center rounded-md text-[var(--color-default)] active:bg-[var(--color-elevated)] disabled:opacity-30"
				style="-webkit-tap-highlight-color: transparent;"
				aria-label="previous frame">
				<svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor"><polygon points="4,8 13,3 13,13" /></svg>
			</button>
			<button type="button" onclick={togglePlay} disabled={steps.length === 0}
				class="inline-flex h-9 w-9 items-center justify-center rounded-full border {playing
					? 'border-[var(--color-ok)] bg-[var(--color-ok)]/15 text-[var(--color-ok)]'
					: 'border-[var(--color-border-strong)] text-[var(--color-bright)]'} disabled:opacity-30"
				style="-webkit-tap-highlight-color: transparent;"
				aria-label={playing ? 'pause' : 'play'}>
				{#if playing}
					<svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor"><rect x="4" y="3" width="3" height="10" /><rect x="9" y="3" width="3" height="10" /></svg>
				{:else}
					<svg viewBox="0 0 16 16" width="12" height="12" fill="currentColor"><polygon points="4,3 13,8 4,13" /></svg>
				{/if}
			</button>
			<button type="button" onclick={stepNext} disabled={steps.length === 0}
				class="inline-flex h-8 w-8 items-center justify-center rounded-md text-[var(--color-default)] active:bg-[var(--color-elevated)] disabled:opacity-30"
				style="-webkit-tap-highlight-color: transparent;"
				aria-label="next frame">
				<svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor"><polygon points="12,8 3,3 3,13" /></svg>
			</button>
			<div class="num ml-1 flex-1 truncate text-[12px] text-[var(--color-bright)]">
				{compLabel}
				{#if stepLabel} · <span class="text-[var(--color-muted)]">{stepLabel}Z</span>{/if}
			</div>
			{#if steps.length > 0}
				<input
					type="range"
					min="0"
					max={steps.length - 1}
					step="1"
					value={markedIdx}
					oninput={(e) => { stopPlay(); stepIdx = Number((e.target as HTMLInputElement).value); syncFrame(); }}
					class="w-24 accent-[var(--color-ok)]"
					aria-label="scrub frames"
				/>
			{/if}
		</div>
	{/if}
</div>

<style>
	.map-canvas {
		width: 100%;
		height: 260px;
	}
</style>
