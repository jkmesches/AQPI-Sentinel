<script lang="ts">
	/**
	 * One console pane: a map, its overlays, and the panel that drives them.
	 *
	 * Rendered once normally and twice in compare mode. Each pane owns its
	 * product, radars, moment, unit and overlays, which is the whole point
	 * of comparing: the only difference on screen should be the thing being
	 * compared.
	 *
	 * The primary pane owns what there can only be one of, namely the time
	 * control strip, the stored prefs and the address bar. A second pane
	 * writing any of those would fight the first for them.
	 *
	 * The two are locked by time rather than by step index. Their products
	 * can have different cadences, so index 12 is not the same minute in
	 * both lists, and slice 8 already established that a position is a time.
	 * Each pane resolves the shared time to its own nearest step.
	 */
	import { onMount, onDestroy, untrack } from 'svelte';
	import { getSite, ALL_OVERLAYS, type HomeView, type Overlay,
	         type Extent, type Product,
	         type MomentPrefixes, type UnitTable } from '$lib/site';
	import { momentChoices, momentDisplay, momentsInView, defaultMoment,
	         prefixFor } from '$lib/map/moments';
	import { rampFor, rampForProduct, tiltRampFor } from '$lib/map/ramps/registry';
	import { rampInUnit } from '$lib/map/ramps/convert';
	import { PALETTE, verdictColors } from '$lib/palette';
	import { unitChoices, defaultUnit, imageUnit, unitNote, unitTitle,
	         resolveUnit } from '$lib/map/units';
	import { decodeLink, encodeLink, hasAny, stepForTime,
	         linkOverlayNames, mergeQuery, STEP_TOLERANCE_MS,
	         type Camera as LinkCamera } from '$lib/map/permalink';
	import { frameOffsetLabel } from '$lib/map/timeAxis';
	import { invert } from '$lib/map/ramps/invert';
	import { OFF_SCALE, overlayFraction, overlayPixel,
	         readoutFor, readoutHint } from '$lib/map/readout';
	import { FrameSampler } from '$lib/map/sampler';
	import { anyAbove, firstReading, topFirst } from '$lib/map/readoutOrder';
	import MapLegend from '$lib/components/MapLegend.svelte';
	import MapCompass from '$lib/components/MapCompass.svelte';
	import { DEFAULT_UI_SCALE, scaled } from '$lib/map/uiScale';
	import { portal } from '$lib/map/portal';
	import { orderSteps } from '$lib/map/steps';
	import { ElevatedSheet } from '$lib/map/layers/elevatedLayer';
	import {
		ElevatedRings, type RingSpec
	} from '$lib/map/layers/elevatedRingLayer';
	import {
		DEFAULT_ALTITUDE_M, MAX_ALTITUDE_M, MIN_ALTITUDE_M, clampAltitude,
		liesOnGround, type Beam, type Corners
	} from '$lib/map/layers/elevatedRaster';
	import {
		addPin, nextPinId, pinLabel, removePin, type Pin
	} from '$lib/map/probe';
	import { resetCamera } from '$lib/map/compass';
	import { barLayout, legendGradient } from '$lib/map/ramps/legend';
	import {
		buildIndex, MAX_HITS, searchEntries, stepHit, type SearchEntry
	} from '$lib/map/search';
	import { PlaceLists, listOf, placePopupHtml } from '$lib/map/searchPlaces';
	import { basemapUrl, swapBasemap, tuneBasemap } from '$lib/map/basemap';
	import { MarkerSizes } from '$lib/map/markerSize';
	import { damPopupHtml, type DamProps } from '$lib/map/damPopup';
	import CameraControls from './CameraControls.svelte';
	import HydrologyControls from './HydrologyControls.svelte';
	import type { Ramp } from '$lib/map/ramps/invert';
	import {
		exportCaption, exportFileName, exportLayout, exportPins, PIN_FONT_PX,
		type Box as ExportBox, type ExportPin
	} from '$lib/map/exportImage';
	interface Props {
		/** 0 is the primary pane, which owns the shared chrome. */
		pane?: number;
		/** Whether a second pane is on screen. */
		compare?: boolean;
		/**
		 * Whether the panes move as one and mark one cursor. False lets each
		 * pane pan and zoom on its own with only its own pointer drawn. Time
		 * and pins stay shared either way.
		 */
		linked?: boolean;
		/** The time both panes show. Written by the primary pane. */
		sharedTime?: string | null;
		/** The camera both panes share. Written by whichever moved last. */
		sharedCamera?: LinkCamera | null;
		/**
		 * The time control's state, published by the primary pane so the
		 * page can draw one strip below both. Drawn inside this pane it
		 * would take height from this pane alone, leaving the two maps
		 * different sizes and covering different ground.
		 */
		timeStrip?: TimeStrip | null;
		/**
		 * The acts a key press can ask of this pane, published so the page
		 * can hold one keydown listener. Two listeners would both answer
		 * one press, stepping time twice and switching both products.
		 */
		paneControls?: PaneControls | null;
		/**
		 * The rendezvous both panes hand their frame swaps to, so neither
		 * paints a new minute while the other is still loading. Null when
		 * the page does not provide one, which fires each pane's swaps on
		 * their own as before.
		 */
		frameGate?: PaneGate | null;
		/** Whether a click pins a value probe on this pane. */
		probing?: boolean;
		/**
		 * The ground the pointer is over, shared by every pane.
		 *
		 * Written by the pane under the pointer and read by the others,
		 * which draw a crosshair at the same place and report their own
		 * product's value there. Two panes each marking their own
		 * pointer are not comparing a point, they are two maps with a
		 * cursor on each.
		 */
		sharedCursor?: { lng: number; lat: number } | null;
		/**
		 * The points the reader has pinned, shared by every pane.
		 *
		 * Shared for the same reason the cursor is. A pin is a place,
		 * and a place pinned in one pane and not the others would make
		 * the panes report different ground.
		 */
		sharedPins?: Pin[];
		/**
		 * How large to draw everything laid over the map.
		 *
		 * One number for the legend, the compass, the display bar and the
		 * cursor readout, set once for the whole console. A reader at a
		 * wall display and a reader on a laptop want different sizes, and
		 * no measurement here can pick for them.
		 */
		uiScale?: number;
		/**
		 * Whether this pane's controls belong in the console's dock.
		 *
		 * One dock beside the panes is one column of controls however
		 * many panes are open, so exactly one pane fills it and the
		 * dock's own tabs say which.
		 */
		inDock?: boolean;
		/**
		 * Whether the toolbar's search box is this pane's.
		 *
		 * It is the box of the pane the dock drives, also while the dock
		 * is closed.
		 */
		hasSearch?: boolean;
	}
	let {
		pane = 0,
		compare = false,
		linked = true,
		sharedTime = $bindable(null),
		sharedCamera = $bindable(null),
		timeStrip = $bindable(null),
		paneControls = $bindable(null),
		frameGate = null,
		probing = false,
		sharedCursor = $bindable(null),
		sharedPins = $bindable([]),
		uiScale = DEFAULT_UI_SCALE,
		inDock = false,
		hasSearch = false
	}: Props = $props();

	/** Whether this pane owns the time strip, the prefs and the address bar. */
	const isPrimary = $derived(pane === 0);

	import maplibregl from 'maplibre-gl';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { sentinel } from '$lib/stores/state.svelte';
	import { theme } from '$lib/stores/theme.svelte';
	import type { TimeStrip } from '$lib/map/paneTime';
	import type { PaneControls, PaneGate, PaneSize } from '$lib/map/paneControls';
	import {
		DEFAULT_OPACITIES, OPACITY_LABELS, OPACITY_LAYERS, isHidden,
		normalizeOpacities, opacityFromPercent, opacityPercent,
		type Opacities, type OpacityLayer
	} from '$lib/map/opacity';
	import { stepProduct } from '$lib/map/keys';
	import {
		formatBearing, formatDistance, isUsable, measureLine,
		segments, totalKm, type LngLat
	} from '$lib/map/measure';
	import { url as apiUrl } from '$lib/origin';
	import { productLabel } from '$lib/format';
	import { unhealthyProducts } from '$lib/productStatus';
	import {
		radarStatusByTarget, radarStatusOf, radarVerdicts, radarStageReadings
	} from '$lib/radarStatus';
	import { diag } from '$lib/diag';
	import { nexradImageUrl, unionExtent } from '$lib/map/nexrad';
	import {
		burnScarAge, burnScarFilter, burnScarWindow, newestBurnScar,
		BURN_SCAR_SOURCE, BURN_SCAR_FILL, BURN_SCAR_LINE
	} from '$lib/map/burnScars';
	import { gaugePopupHtml, hasForecast, type GaugeProps } from '$lib/map/gaugePopup';
	import { showGaugeFlow } from '$lib/map/gaugeFlow';
	import { watchCameras } from '$lib/map/cameraFeed';
	import { cameraPopupHtml, cameraSite, panToFit } from '$lib/map/cameras';
	import { canHover, gaugeKey, NameLabel } from '$lib/map/gaugeHover';
	import { whileVisible } from '$lib/whileVisible';
	import { selectionBounds, toggleId, uniqueIds } from '$lib/map/selection';
	import { beforeIdFor } from '$lib/map/layers/stack';
	import {
		LoadPace, nextInterestingStep, readyAhead, remainingDwell, steadyDwell, stepTo,
		dwellAfter, dwellFor, normalizeSpeed, DEFAULT_SPEED, FAILURES_TO_SLOW
	} from '$lib/map/playback';
	import {
		compositeImagePath, compositeKey, compositeStepsPath, extentCorners, scanBuster,
		scanImagePath, tiltImagePath,
		type ImageCorners
	} from '$lib/map/frames';
	import { frameStore, sampled, sourceUrl } from '$lib/map/browserFrames';
	import { loadOrder, NEAR_FRAMES, type FrameRef, type LoadedFrame } from '$lib/map/frameStore';
	import { GATE_WAIT_MS } from '$lib/map/frameGate';
	import {
		LayerBuilds, buildClaims, prepareFrame,
		type FrameApply, type LayerModule
	} from '$lib/map/layers/registry';
	import { reservoirsLayer, riversLayer, watershedsLayer } from '$lib/map/layers/geography';
	import {
		ensureTerrainSource, removeTerrainSourceIfUnused, terrainLayer
	} from '$lib/map/layers/terrain';
	import { burnScarsLayer } from '$lib/map/layers/burnScars';
	import { CAMERA_LAYER, camerasLayer } from '$lib/map/layers/cameras';
	import { GAUGE_LAYER, LIVE_STATUS, streamGaugesLayer } from '$lib/map/layers/streamGauges';
	import {
		frameExtent, isSelectable, radarPointsGeo, radarRangesGeo, rangeSpanDeg,
		ringShown, shownRadars
	} from '$lib/radarGeo';
	import { buildSharedTimeline } from '$lib/radarTimeline';
	import { loadPrefs, savePrefs, clearPrefs, DEFAULT_PREFS,
	         BURN_SCAR_YEARS_MIN, BURN_SCAR_YEARS_MAX, TERRAIN_PITCH } from '$lib/mapPrefs';
	import { parseStepTs } from '$lib/gaugeSeries';

	interface RadarMeta {
		id: string;
		lat: number;
		lon: number;
		range_m: number;
		kind: string;
		name: string;
		folder: string | null;
		elevations: number[] | null;
		frame_half_m?: number;
		scan?: boolean;
	}

	let mapDiv: HTMLDivElement;
	/** The map's size in CSS pixels, which limits a camera's popup in `app.css`. */
	let mapWidth = $state(0);
	let mapHeight = $state(0);
	let map: maplibregl.Map | undefined;
	let resizeObs: ResizeObserver | undefined;
	let radars = $state<RadarMeta[]>([]);
	// One-shot — flips to true once the style has loaded for the first time
	// and stays true. Don't use isStyleLoaded(): it flickers to false every
	// time we call setData on a source, which would race our own mutators.
	let styleReady = false;
	// Tracks WebGL context loss — same problem the mobile map handles. On
	// desktop it's rare (typically only the GPU driver crashing) but the
	// same `this.style is undefined` traceback can fire, so we guard the
	// same way.
	let mapDead = $state(false);
	function mapAlive(): boolean {
		return !!(map && !mapDead && (map as any).style);
	}

	/**
	 * Which of the frame store's places one of this pane's layers shows in.
	 *
	 * @param layer The layer, such as `composite` or `radar:XEBY`.
	 * @returns A name no other pane uses.
	 */
	const slotOf = (layer: string): string => `${pane}:${layer}`;

	// Debounce helper for sync functions that get hammered by scrubber drags
	// or rapid button presses.
	function debounce<T extends unknown[]>(fn: (...a: T) => void, ms: number) {
		let h: ReturnType<typeof setTimeout> | undefined;
		const wrapped = (...args: T) => {
			if (h) clearTimeout(h);
			h = setTimeout(() => {
				h = undefined;
				fn(...args);
			}, ms);
		};
		wrapped.flush = () => { if (h) { clearTimeout(h); h = undefined; fn(...([] as unknown as T)); } };
		return wrapped;
	}

	// Composite products available on the map. IDs mirror backend/config.py
	// PRODUCTS table; "none" is the explicit off state. Radar composites
	// approved 2026-05-18; Atmospheric Forecast composites added on user
	// request 2026-05-18.
	type Composite =
		| 'none'
		| 'qpe_15min'
		| 'qpe_1hr'
		| 'precip_rate_radar'
		| 'comp_ref'
		| 'comp_now'
		| 'fcst_total_precip'
		| 'fcst_total_precip_cum'
		| 'fcst_precip_rate'
		| 'fcst_temp'
		| 'water_depth'
		| 'water_level'
		| 'max_water_depth'
		| 'max_water_level';
	// Default to Reflectivity composite — most useful at-a-glance view.
	let composite = $state<Composite>('comp_ref');
	let nexradEnabled = $state(false);
	// One per raster layer. They stack on the same ground, so the question a
	// reader has is which to fade against the others, and the single slider
	// this replaces could not answer it: it moved the radars alone, while
	// the composite sat at a hard-coded 0.7 and NEXRAD at 0.6.
	let layerOpacity = $state<Opacities>({ ...DEFAULT_OPACITIES });
	const overlayOpacity = $derived(layerOpacity.radars);


	// Geographic reference layers, all off by default and persisted across
	// reloads. `reservoirsOn` is the dams.
	let watershedsOn = $state(false);
	let riversOn = $state(false);
	let reservoirsOn = $state(false);
	let terrainOn = $state(false);
	let streamGaugesOn = $state(false);
	let burnScarsOn = $state(false);
	let camerasOn = $state(false);
	// Oldest scar drawn, in years since ignition. Bounded by the constants
	// mapPrefs clamps to, so the slider and the restored value agree.
	let burnScarYears = $state(DEFAULT_PREFS.burnScarYears);
	const WATERSHEDS_KEY = 'sentinel-map-watersheds';
	const RESERVOIRS_KEY = 'sentinel-map-reservoirs';
	const TERRAIN_KEY = 'sentinel-map-terrain';
	const STREAM_GAUGES_KEY = 'sentinel-map-stream-gauges';

	// Lazy-loaded GeoJSON data, fetched the first time a layer is enabled.
	// === Load-bearing: image overlays go BENEATH the radar markers ===
	//
	// The marker layers are built in one pass at style load (range-fill,
	// range-stroke, radar-halo, radar-point, radar-label) so they stack in that
	// order. Image overlays are added and removed dynamically afterwards, which
	// puts them at the TOP of the stack unless a beforeId says otherwise — and
	// an opaque raster over the dots makes the radars unreadable and unclickable,
	// which is the whole interaction on this map.
	//
	// `range-fill` is the lowest marker layer, so inserting before it keeps every
	// marker and range ring above the imagery. The existence check matters: a
	// beforeId that is not on the map makes MapLibre throw, and overlays can be
	// requested before the marker layers exist (theme swap, early scrub). In that
	// window top-of-stack is correct anyway, because the markers are added above.
	const MARKER_BASE_LAYER = 'range-fill';

	function addOverlayBelowMarkers(m: maplibregl.Map, layer: maplibregl.AddLayerObject) {
		m.addLayer(layer, m.getLayer(MARKER_BASE_LAYER) ? MARKER_BASE_LAYER : undefined);
	}

	// Where one vector overlay goes, from the order declared in
	// $lib/map/layers/stack. These all used `beforeId: 'radar-halo'`, which
	// puts each immediately under the markers and leaves their order among
	// themselves to whichever fetch returned first. The visual baseline
	// caught watershed-line landing either side of burn-scar-line across
	// runs of identical code.
	const vectorBefore = (id: string) =>
		beforeIdFor(id, (x) => !!map?.getLayer(x));

	// Whether any gauge on the map has a flow class, for the key.
	let gaugesRanked = $state(false);
	const gaugeLayer = streamGaugesLayer(fetch,
		{ onShown: (ranked) => { gaugesRanked = ranked; } });

	const cameraLayer = camerasLayer({ get profile() { return siteProfile; } });

	// The overlays that the registry owns.
	//
	// Watersheds and reservoirs shared one `refreshGeography`, and the
	// watershed branch's mid-fetch bail returned out of the whole function,
	// so a theme swap at the wrong moment left the reservoirs unbuilt until
	// something else triggered a pass. A module each ends that.
	const OVERLAY_MODULES: LayerModule[] = [
		watershedsLayer,
		riversLayer,
		reservoirsLayer,
		terrainLayer(),
		gaugeLayer,
		burnScarsLayer({
			// Read through a getter and a thunk, so a module built once still
			// sees the current profile and slider value on every pass.
			get profile() { return siteProfile; },
			years: () => burnScarYears,
			onLoaded: (through) => { burnScarThrough = through; }
		}),
		cameraLayer
	];

	/** Whether each overlay should be on, by module id. */
	const overlayEnabled = (id: string) =>
		({
			watersheds: watershedsOn, rivers: riversOn, reservoirs: reservoirsOn,
			terrain: terrainOn, streamGauges: streamGaugesOn, burnScars: burnScarsOn,
			cameras: camerasOn
		})[id] ?? false;

	// What failed in the last pass, by module id.
	//
	// The registry returns errors rather than throwing them, and an error
	// with nowhere to go is a swallowed one. The probe publishes this, so a
	// layer that stopped building shows up in validation_tests/visual
	// instead of as a map quietly missing an overlay.
	let overlayErrors = $state<Record<string, string>>({});

	/** What each overlay was last built with, so a toggle rebuilds only its own. */
	const layerBuilds = new LayerBuilds();

	/** How many passes each overlay has been through, for the probe. */
	let overlayBuilds = $state<Record<string, number>>({});

	/**
	 * Build the overlays whose inputs changed, and leave the rest alone.
	 *
	 * @param t The theme to draw in.
	 * @param all True to rebuild every module, for a new style whose
	 *     layers are gone whatever this cache remembers.
	 */
	async function applyOverlays(
		t: 'light' | 'dark', all = false
	): Promise<void> {
		if (!map || !styleReady) return;
		const m = map;
		if (all) layerBuilds.forget();
		const claims = layerBuilds.claim(OVERLAY_MODULES,
			(id) => `${t}:${overlayEnabled(id) ? 'on' : 'off'}`);
		if (claims.length === 0) return;
		// Untracked, both here and for the errors below. This runs inside
		// the effect that watches the overlay toggles, so reading state it
		// goes on to write would make that effect depend on its own
		// output. Svelte reruns such an effect until it gives up, which
		// was 1,002 rebuild passes of all five overlays from one click.
		const counts = { ...untrack(() => overlayBuilds) };
		for (const { mod } of claims) counts[mod.id] = (counts[mod.id] ?? 0) + 1;
		overlayBuilds = counts;
		const outcomes = await buildClaims(layerBuilds, claims, (mod) => ({
			map: m,
			theme: t,
			enabled: overlayEnabled(mod.id),
			before: vectorBefore,
			alive: () => map === m && styleReady
		}));
		const errors: Record<string, string> = { ...untrack(() => overlayErrors) };
		for (const o of outcomes) {
			if (o.error) errors[o.id] = o.error;
			else delete errors[o.id];
		}
		overlayErrors = errors;
	}

	// Newest ignition in the loaded file, e.g. "Dec 2025". Empty until the
	// data arrives, and the panel hides the line rather than showing a date
	// it does not have.
	let burnScarThrough = $state('');

	/**
	 * Fetch this deployment's burn-scar perimeters.
	 *
	 * The asset is per profile, unlike the watershed and reservoir files in
	 * $lib/map/layers/geography: the NorCal and SoCal perimeter sets are
	 * different data clipped to different boxes. The profile slug is
	 * validated in $lib/site before it reaches this path. Returns an empty
	 * collection on a missing file, so a deployment whose file has not been
	 * generated draws nothing rather than throwing.
	 */
	// Per-radar moment chooser — applies to every active overlay.
	// Radar id to moment label to published prefix, from /api/version. Null
	// until it answers, and on a backend that predates the field, in which
	// case the picker keeps LEGACY_MOMENTS.
	let momentPrefixes = $state<MomentPrefixes | null>(null);
	// Product id to the units it publishes and what the mount held for
	// each. Null until /api/version answers, and on a backend that predates
	// the field, in which case no unit control is offered.
	let productUnits = $state<UnitTable | null>(null);
	// Which unit the composite is shown in. Null for a product published in
	// one unit, which leaves the parameter off the request.
	//
	// Deliberately not stored in prefs. Every load starts on the canonical
	// unit, which is the one the L1 checks measure, so a reader never meets
	// a unit they no longer remember choosing. The permalink carries it
	// instead, where it is visible and shared on purpose.
	let currentUnit = $state<string | null>(null);
	const unitOptions = $derived(unitChoices(productUnits, composite));
	const unitWarning = $derived(unitNote(unitOptions, currentUnit));
	// The unit to request steps and frames in, which differs from the one
	// on screen where the product's millimeters are converted from inches.
	const frameUnit = $derived(imageUnit(unitOptions, currentUnit));
	// The composite's color table, in the unit on screen.
	const compositeRamp = $derived.by(() => {
		if (composite === 'none') return null;
		const painted = rampForProduct(composite, frameUnit);
		if (!painted || !currentUnit || currentUnit === frameUnit) return painted;
		return rampInUnit(painted, currentUnit);
	});
	// A unit belongs to one product. Carrying "mm/h" across to a product
	// whose units are "in" and "mm" would send a label the backend answers
	// 400 to, so the selection is re-resolved against each new product.
	$effect(() => {
		void composite;
		void productUnits;
		const resolved = resolveUnit(unitOptions, untrack(() => currentUnit));
		if (resolved !== untrack(() => currentUnit)) currentUnit = resolved;
	});
	// The label the scan route takes. A string rather than a union, because
	// the set is the deployment's: AQPI writes "Differential Reflectivity"
	// where XQPI writes "DifferentialReflectivity", and XQPI has no RhoHV.
	type Moment = string;
	let currentMoment = $state<Moment>('Reflectivity');
	// What to offer until /api/version answers, and on a backend too old to
	// send the table. AQPI's five, which is what this list always was.
	const LEGACY_MOMENTS = ['Reflectivity', 'Velocity',
		'Differential Reflectivity', 'PhiDP', 'RhoHV'];
	const MOMENTS = $derived(momentChoices(momentPrefixes, LEGACY_MOMENTS));

	/**
	 * The ramp the legend draws, or null when none was measured.
	 *
	 * Keyed on the first active radar, because the legend names one scale and
	 * two radars can paint from different tables. The C-band shares the
	 * X-bands' reflectivity and velocity and has its own ZDR and PhiDP, so a
	 * legend taken from whichever radar happened to be first would be wrong
	 * for the other half of the time.
	 */
	// The cursor readout. The sampler holds the frame on screen, and
	// readoutFrame says which radar's box it was placed in; both are null
	// whenever more than one radar is on, since the readout names one scale.
	// === Measure tool ===
	//
	// Not persisted. A path drawn over yesterday's weather and restored
	// today measures ground the reader was not looking at, and a line on
	// the map with no memory of why it is there reads as a fault.
	let measuring = $state(false);
	let measurePoints = $state<LngLat[]>([]);
	const measureLegs = $derived(segments(measurePoints));
	const measureTotalKm = $derived(totalKm(measurePoints));
	const MEASURE_SOURCE = 'measure-path';
	const MEASURE_LINE_LAYER = 'measure-path-line';
	const MEASURE_POINT_LAYER = 'measure-path-points';

	/**
	 * Draw the measured path, or take it off the map.
	 *
	 * The source is replaced rather than removed between clicks, because
	 * removing and re-adding a layer on every click moves it in paint
	 * order and it ends up under the overlays it is being drawn over.
	 */
	function syncMeasureLayer(): void {
		if (!map || !styleReady || !mapAlive()) return;
		const good = measurePoints.filter(isUsable);
		const data: GeoJSON.FeatureCollection = {
			type: 'FeatureCollection',
			features: [
				...(measureLine(measurePoints) ? [measureLine(measurePoints)!] : []),
				...good.map((p, i) => ({
					type: 'Feature' as const,
					properties: { index: i },
					geometry: { type: 'Point' as const, coordinates: [p.lng, p.lat] }
				}))
			]
		};
		const existing = map.getSource(MEASURE_SOURCE) as
			maplibregl.GeoJSONSource | undefined;
		if (existing) {
			existing.setData(data);
			return;
		}
		map.addSource(MEASURE_SOURCE, { type: 'geojson', data });
		map.addLayer({
			id: MEASURE_LINE_LAYER,
			type: 'line',
			source: MEASURE_SOURCE,
			filter: ['==', ['geometry-type'], 'LineString'],
			layout: { 'line-cap': 'round', 'line-join': 'round' },
			paint: {
				'line-color': '#ffffff',
				'line-width': 2,
				'line-dasharray': [2, 1.5]
			}
		});
		map.addLayer({
			id: MEASURE_POINT_LAYER,
			type: 'circle',
			source: MEASURE_SOURCE,
			filter: ['==', ['geometry-type'], 'Point'],
			paint: {
				'circle-radius': 4,
				'circle-color': '#ffffff',
				'circle-stroke-width': 1.5,
				'circle-stroke-color': '#000000'
			}
		});
	}

	/** Turn the measure tool on or off, clearing the path on the way out. */
	function toggleMeasure(): void {
		measuring = !measuring;
		if (!measuring) measurePoints = [];
		if (map && mapAlive()) {
			map.getCanvas().style.cursor = measuring ? 'crosshair' : '';
		}
	}

	/** Drop the last point, or leave the tool if there is none. */
	function undoMeasurePoint(): void {
		if (measurePoints.length === 0) {
			toggleMeasure();
			return;
		}
		measurePoints = measurePoints.slice(0, -1);
	}

	// === Export ===
	//
	// The caption and the color bar are burned into the pixels, because a
	// screenshot pasted into a thread has no address bar and no legend
	// panel, and a frame of reflectivity with neither is a picture of
	// green blobs that may be three hours old.
	let exporting = $state(false);
	let exportError = $state<string | null>(null);

	/**
	 * Draw the color bar into the exported image.
	 *
	 * Drawn from the same ramp the on-screen legend uses and through the
	 * same tick geometry, so the two cannot disagree about what a color
	 * means.
	 *
	 * @param ctx Where to draw.
	 * @param box Where the bar goes.
	 * @param ramp The ramp to draw.
	 * @param ink The text color.
	 */
	function drawExportLegend(
		ctx: CanvasRenderingContext2D,
		box: ExportBox,
		ramp: Ramp,
		ink: string
	): void {
		const charPx = 5.4;
		const layout = barLayout(ramp, box.width, charPx, 1);
		const left = box.x + layout.padPx;
		const grad = ctx.createLinearGradient(left, 0, left + layout.barPx, 0);
		for (const stop of legendGradient(ramp)) {
			grad.addColorStop(Math.min(1, Math.max(0, stop.offset)), stop.color);
		}
		ctx.fillStyle = grad;
		ctx.fillRect(left, box.y, layout.barPx, box.height);
		ctx.strokeStyle = ink;
		ctx.lineWidth = 1;
		ctx.strokeRect(left + 0.5, box.y + 0.5, layout.barPx - 1,
			box.height - 1);
		ctx.fillStyle = ink;
		ctx.font = '9px ui-monospace, monospace';
		ctx.textBaseline = 'top';
		for (const tick of layout.ticks) {
			ctx.textAlign = 'center';
			ctx.fillText(tick.label, left + tick.at * layout.barPx,
				box.y + box.height + 3);
		}
		ctx.textAlign = 'right';
		ctx.fillText(ramp.label, box.x + box.width, box.y - 12);
	}

	/**
	 * Draw one pinned probe into the exported image, as the map shows it.
	 *
	 * @param ctx Where to draw.
	 * @param pin The probe and its place.
	 * @param color Reads one of the theme's colors by name.
	 */
	function drawExportPin(
		ctx: CanvasRenderingContext2D, pin: ExportPin, color: (name: string) => string
	): void {
		const ring = (width: number, stroke: string) => {
			ctx.beginPath();
			ctx.arc(pin.x, pin.y, 7 * pin.scale, 0, 2 * Math.PI);
			ctx.lineWidth = width * pin.scale;
			ctx.strokeStyle = stroke;
			ctx.stroke();
		};
		ring(3.5, color('--color-canvas'));
		ring(1.5, color('--color-accent'));
		ctx.beginPath();
		ctx.arc(pin.x, pin.y, 1.5 * pin.scale, 0, 2 * Math.PI);
		ctx.fillStyle = color('--color-accent');
		ctx.fill();

		const { x, y, width, height } = pin.box;
		ctx.fillStyle = color('--color-canvas');
		ctx.fillRect(x, y, width, height);
		ctx.lineWidth = pin.scale;
		ctx.strokeStyle = color('--color-border-strong');
		ctx.strokeRect(x, y, width, height);
		ctx.fillStyle = color('--color-bright');
		ctx.font = `${PIN_FONT_PX * pin.scale}px ui-monospace, monospace`;
		ctx.textAlign = 'center';
		ctx.textBaseline = 'middle';
		ctx.fillText(pin.text, x + width / 2, y + height / 2);
	}

	/**
	 * Compose the exported image and hand it to the browser.
	 *
	 * Reads the map canvas directly, which needs `preserveDrawingBuffer`
	 * on the map. A failure is reported in the panel rather than thrown,
	 * because the only thing a reader can do about a tainted or missing
	 * canvas is take an ordinary screenshot, and an export that silently
	 * does nothing looks like a dead button.
	 */
	async function exportImage(): Promise<void> {
		exportError = null;
		if (!map || !mapAlive()) {
			exportError = 'the map is not ready';
			return;
		}
		exporting = true;
		try {
			// One repaint first, so the buffer holds the frame on screen
			// rather than whatever was last drawn before an idle period.
			map.triggerRepaint();
			await new Promise<void>((resolve) => {
				requestAnimationFrame(() => resolve());
			});
			const src = map.getCanvas();
			const layout = exportLayout(src.width, src.height,
				activeRamp !== null);
			const out = document.createElement('canvas');
			out.width = layout.width;
			out.height = layout.height;
			const ctx = out.getContext('2d');
			if (!ctx) {
				exportError = 'this browser gave no 2d canvas';
				return;
			}
			const dark = theme.resolved === 'dark';
			const ground = dark ? '#0b0f0d' : '#f6f7f6';
			const ink = dark ? '#e6ece8' : '#1b211e';
			const faint = dark ? '#8d9a93' : '#5a635e';
			ctx.fillStyle = ground;
			ctx.fillRect(0, 0, out.width, out.height);
			ctx.drawImage(src, layout.map.x, layout.map.y,
				layout.map.width, layout.map.height);

			ctx.font = `${PIN_FONT_PX}px ui-monospace, monospace`;
			const styles = getComputedStyle(map.getContainer());
			for (const pin of exportPins(pinMarks, layout.map, mapSize().width, uiScale,
				(text) => ctx.measureText(text).width)) {
				drawExportPin(ctx, pin, (name) => styles.getPropertyValue(name).trim());
			}

			const caption = exportCaption({
				site: siteName,
				product: productLabel(composite),
				moment: composite === 'none' ? currentMoment : null,
				unit: currentUnit,
				stepLabel,
				radars: [...activeRadars].sort(),
				source: dataSource
			});
			ctx.textBaseline = 'top';
			ctx.textAlign = 'left';
			ctx.fillStyle = ink;
			ctx.font = '600 15px ui-sans-serif, system-ui, sans-serif';
			ctx.fillText(caption.title, layout.footer.x, layout.footer.y + 8);
			ctx.font = '13px ui-monospace, monospace';
			ctx.fillText(caption.when, layout.footer.x, layout.footer.y + 28);
			ctx.fillStyle = faint;
			ctx.font = '10px ui-sans-serif, system-ui, sans-serif';
			ctx.fillText(caption.credit, layout.footer.x,
				layout.footer.y + 47);

			if (layout.legend && activeRamp) {
				drawExportLegend(ctx, layout.legend, activeRamp, faint);
			}

			const blob = await new Promise<Blob | null>((resolve) => {
				out.toBlob(resolve, 'image/png');
			});
			if (!blob) {
				exportError = 'the image could not be encoded';
				return;
			}
			const url = URL.createObjectURL(blob);
			const a = document.createElement('a');
			a.href = url;
			a.download = exportFileName(composite, stepLabel);
			a.click();
			// Revoked on the next tick rather than immediately: Safari
			// reads the href after the click returns.
			setTimeout(() => URL.revokeObjectURL(url), 10_000);
		} catch (e) {
			exportError = e instanceof Error ? e.message : String(e);
		} finally {
			exporting = false;
		}
	}

	// === Place search ===
	//
	// Over this deployment's own datasets, with no geocoder. The CSU
	// namespace has no public internet route, so a search that called one
	// would work here and fail there, which is the worst place for a
	// feature to differ.
	let searchText = $state('');
	let searchOpen = $state(false);
	let searchHit = $state(-1);
	// Raw, because a proxy around each of several thousand entries is slow.
	let searchPlaces = $state.raw<SearchEntry[]>([]);
	/** The kinds whose list couldn't be read. */
	let searchMissing = $state.raw<string[]>([]);
	let searchLoading = $state(false);
	const placeLists = new PlaceLists();
	let searchInput: HTMLInputElement | undefined = $state();

	const searchIndex = $derived(buildIndex([
		...radars.map((r) => ({
			id: r.id,
			name: r.name || r.id,
			kind: 'radar',
			lng: r.lon,
			lat: r.lat,
			detail: r.id,
			aliases: [r.id],
			zoom: 9
		})),
		...searchPlaces
	]));
	const searchMatches = $derived(searchEntries(searchIndex, searchText, Infinity));
	const searchHits = $derived(searchMatches.slice(0, MAX_HITS));

	/** What the box finds here, for the message when nothing matches. */
	const searchKinds = $derived(['radars', ...([
		['rivers', 'rivers'], ['rivers', 'lakes'], ['reservoirs', 'dams'],
		['stream_gauges', 'gauges'], ['watersheds', 'watersheds'], ['burn_scars', 'burn scars'],
		['cameras', 'cameras']
	] as [Overlay, string][]).filter(([o]) => hasOverlay(o)).map(([, kind]) => kind)]);

	/**
	 * Read the place lists into the search index.
	 *
	 * On the first use of the box rather than at load, since most visits never
	 * search.
	 */
	async function loadSearchPlaces(): Promise<void> {
		if (!placeLists.due()) return;
		searchLoading = true;
		await placeLists.load(overlays, siteProfile);
		searchPlaces = placeLists.places;
		searchMissing = placeLists.missing;
		searchLoading = false;
	}

	/** Turn on the overlay that draws a search result. */
	function showOverlayOf(entry: SearchEntry): void {
		if (entry.overlay === 'watersheds') watershedsOn = true;
		if (entry.overlay === 'rivers') riversOn = true;
		if (entry.overlay === 'reservoirs') reservoirsOn = true;
		if (entry.overlay === 'streamGauges') streamGaugesOn = true;
		if (entry.overlay === 'cameras') camerasOn = true;
		if (entry.overlay === 'burnScars') {
			burnScarsOn = true;
			const years = burnScarWindow(Number(entry.props?.ALARM_DATE));
			burnScarYears = Math.min(BURN_SCAR_YEARS_MAX, Math.max(burnScarYears, years));
		}
	}

	/** Open a search result's popup. A radar's pin already has its name. */
	function openPlace(entry: SearchEntry): void {
		const at: [number, number] = [entry.lng, entry.lat];
		if (entry.kind === 'gauge') {
			void openGauge(entry.props as unknown as GaugeProps & { status: string }, at);
		} else if (entry.kind === 'dam') {
			openPopup(at, damPopupHtml(entry.props as unknown as DamProps));
		} else if (entry.kind === 'camera') {
			openCameras(entry.props ?? {}, at);
		} else if (entry.kind !== 'radar') {
			openPopup(at, placePopupHtml(entry));
		}
	}

	/** Show a search result, move the camera to it, and close the box. */
	function goToPlace(entry: SearchEntry): void {
		if (!map || !mapAlive()) return;
		showOverlayOf(entry);
		openPlace(entry);
		if (entry.bounds) {
			map.fitBounds(
				[[entry.bounds[0], entry.bounds[1]],
					[entry.bounds[2], entry.bounds[3]]],
				{ padding: 48, duration: 600, maxZoom: 13 });
		} else {
			map.flyTo({
				center: [entry.lng, entry.lat],
				zoom: entry.zoom ?? 10,
				duration: 800
			});
			// The flight puts the place in the middle, where a picture doesn't fit below it.
			if (entry.kind === 'camera') fitPopupWhenStill();
		}
		searchOpen = false;
		searchText = '';
		searchHit = -1;
	}

	/**
	 * Handle a key inside the search box.
	 *
	 * The box swallows every key it handles, and the console's own
	 * listener already leaves an input alone, so nothing here can reach
	 * the map.
	 *
	 * @param e The press.
	 */
	function onSearchKey(e: KeyboardEvent): void {
		if (e.key === 'Escape') {
			searchOpen = false;
			searchText = '';
			searchHit = -1;
			searchInput?.blur();
			return;
		}
		if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
			e.preventDefault();
			searchHit = stepHit(searchHit, searchHits.length,
				e.key === 'ArrowDown' ? 1 : -1);
			return;
		}
		if (e.key === 'Enter') {
			e.preventDefault();
			const pick = searchHits[searchHit >= 0 ? searchHit : 0];
			if (pick) goToPlace(pick.entry);
		}
	}

	const sampler = new FrameSampler(bumpRadarFrames);
	let readoutFrame = $state<
		{ extent: Extent; radar: string } | null>(null);
	/**
	 * One held frame per active radar, for reading values off several.
	 *
	 * `sampler` above holds whichever radar is alone on screen, which
	 * is the common case and the cheap one. With two or more on, the
	 * legend draws their shared scale, so the readout has to answer
	 * across all of them or it promises a number it will not give.
	 * One decoded frame per radar costs about 2 MB and there are at
	 * most six.
	 */
	const radarSamplers = new Map<string,
		{ sampler: FrameSampler; extent: Extent }>();
	/** Bumped when a held frame changes or reads back better, so the readout reruns. */
	let radarFramesAt = $state(0);
	/**
	 * The moment the held frames were drawn for.
	 *
	 * Plain, not `$state`: it is written by the effect that reads it, and
	 * the only reader is that effect. Tracking it would be the update
	 * loop described below.
	 */
	let heldMoment = '';
	/**
	 * Say that the held frames changed.
	 *
	 * The read is untracked because one caller is an effect, and `x += 1`
	 * reads before it writes. That made the effect depend on the counter
	 * it bumps, which is the Svelte 5 update-depth loop: the component
	 * threw effect_update_depth_exceeded at mount and took the dock's
	 * radar rows, the legend and the readout down with it.
	 */
	function bumpRadarFrames(): void {
		radarFramesAt = untrack(() => radarFramesAt) + 1;
	}
	/**
	 * Bumped when an image overlay's layer is added or removed, which is
	 * when the map's paint order can change. The map itself is not
	 * reactive, so the legend reads its order on this signal.
	 */
	let overlayOrderAt = $state(0);
	/** Say that the overlay layers changed, untracked for the reason above. */
	function bumpOverlayOrder(): void {
		overlayOrderAt = untrack(() => overlayOrderAt) + 1;
	}
	// The composite's own held frame. Separate from the radar sampler
	// rather than shared, because both can be on screen at once and the
	// composite is the one the cursor is over nearly everywhere.
	const compSampler = new FrameSampler(bumpRadarFrames);
	let compFrame = $state<
		{ extent: Extent; product: string; unit: string | null; key: string } | null>(null);
	// The tilt frame on screen, held apart from the radar samplers. Those
	// hold Chivo frames, painted from other tables over other ranges, and
	// the tilt radar's own Chivo frame stays held while its tilt shows. A
	// shared slot would read one through the other's ramp whenever a tilt
	// frame failed to load.
	const tiltSampler = new FrameSampler(bumpRadarFrames);
	let tiltFrame = $state<
		{ extent: Extent; radar: string; moment: string } | null>(null);
	let readoutValue = $state<string | null>(null);
	/** The table the reading was taken through, for the chip's hint. */
	let readoutRamp = $state<Ramp | null>(null);
	let readoutAt = $state<{ x: number; y: number } | null>(null);

	/**
	 * Read the value under a map position, or clear the readout.
	 *
	 * Null for a cursor off the overlay, over a transparent pixel, or over a
	 * color no stop is within tolerance of. A guess there would put a
	 * confident dBZ on a road name, which is the failure the whole ramp
	 * measurement exists to prevent.
	 *
	 * @param lngLat Where the pointer is.
	 * @param point Where that is on screen, for placing the chip.
	 */
	function readAt(
		lngLat: { lng: number; lat: number },
		point: { x: number; y: number }
	): void {
		const got = readingAt(lngLat);
		readoutValue = got?.text ?? null;
		readoutRamp = got?.ramp ?? null;
		readoutAt = got ? point : null;
	}

	/**
	 * Show the composite in another unit.
	 *
	 * Clears the readout, which on a touch screen stays up after the tap
	 * and would keep the old unit's number beside the new legend.
	 *
	 * @param unit The label the reader picked.
	 */
	function pickUnit(unit: string): void {
		currentUnit = unit;
		readoutValue = null;
		readoutAt = null;
	}

	/**
	 * What this pane's imagery says at one ground point.
	 *
	 * Split out of readAt so a pane can answer for a point the pointer
	 * is not in, which is what the shared cursor asks of every pane but
	 * the one being hovered.
	 *
	 * @param lngLat The ground to read.
	 * @returns The reading, or null where nothing can be read.
	 */
	function valueAt(
		lngLat: { lng: number; lat: number }
	): string | null {
		return readingAt(lngLat)?.text ?? null;
	}

	/** One overlay the readout can read, with the table its colors mean. */
	interface ReadableOverlay {
		layerId: string;
		ramp: Ramp;
		from: FrameSampler;
		extent: Extent;
	}

	/**
	 * Every overlay with a held frame and a measured ramp, in no order.
	 *
	 * Each carries its own ramp, since a radar drawn over the composite is
	 * painted from the radar's table, not the composite's. An overlay at
	 * zero opacity is not on screen and is left out.
	 *
	 * @returns The candidates for `topFirst` to order.
	 */
	function readableOverlays(): ReadableOverlay[] {
		void radarFramesAt;
		const out: ReadableOverlay[] = [];
		// The last product's frame stays up until the new one's has loaded,
		// and the ramp is already the new one's.
		if (compositeRamp && compFrame && compFrame.product === composite
			&& layerOpacity.composite > 0) {
			out.push({ layerId: 'comp-overlay-layer', ramp: compositeRamp, from: compSampler,
				extent: compFrame.extent });
		}
		if (overlayOpacity <= 0) return out;
		// A held tilt frame for another radar or moment says nothing about
		// what is on screen now.
		const tiltRadar = tiltOverlayRadarId();
		const tiltMoment = tiltSourceFor(currentMoment);
		const tiltRamp = tiltRadar && tiltMoment ? tiltRampFor(tiltRadar, tiltMoment) : null;
		if (tiltRamp && tiltFrame && tiltFrame.radar === tiltRadar
			&& tiltFrame.moment === tiltMoment) {
			out.push({ layerId: 'tilt-overlay-layer', ramp: tiltRamp, from: tiltSampler,
				extent: tiltFrame.extent });
		}
		for (const [id, held] of radarSamplers) {
			const prefix = drawsMoment(id) ? prefixFor(momentPrefixes, id, currentMoment) : null;
			const ramp = prefix ? rampFor(id, prefix) : null;
			if (ramp) {
				out.push({ layerId: radarLayerId(id), ramp, from: held.sampler,
					extent: held.extent });
			}
		}
		return out;
	}

	/**
	 * What the topmost painted overlay says at one ground point.
	 *
	 * Walks the overlays in the map's own paint order (see
	 * $lib/map/readoutOrder), so the reading is the pixel the reader is
	 * looking at. A transparent pixel lets the layer below show through, and
	 * the walk goes on to it.
	 *
	 * @param lngLat The ground to read.
	 * @returns The text and the ramp it was read through, or null.
	 */
	function readingAt(
		lngLat: { lng: number; lat: number }
	): { text: string; ramp: Ramp } | null {
		if (!map) return null;
		const got = firstReading(topFirst(readableOverlays(), map.getLayersOrder()),
			(o) => sampleAt(o.ramp, o.from, o.extent, lngLat));
		return got ? { text: got.reading, ramp: got.layer.ramp } : null;
	}

	/**
	 * Read one held frame at a ground point.
	 *
	 * @param ramp The table to read the color through.
	 * @param from The frame's pixels.
	 * @param extent Where that frame sits on the ground.
	 * @param lngLat The point to read.
	 * @returns The reading, or null where the frame says nothing there.
	 */
	function sampleAt(
		ramp: Ramp, from: FrameSampler, extent: Extent,
		lngLat: { lng: number; lat: number }
	): string | null {
		const size = from.size;
		if (!size) return null;
		const f = overlayFraction(extentCorners(extent), lngLat.lng, lngLat.lat);
		if (!f) return null;
		const px = overlayPixel(f, size.width, size.height);
		const rgba = from.at(px.x, px.y);
		if (!rgba) return null;
		return readoutFor(ramp, rgba,
			invert(ramp, [rgba[0], rgba[1], rgba[2]], rgba[3], { exact: from.exact }));
	}

	// Drop the held frame the moment it stops being the one on screen. A
	// second radar coming on, or the only one going off, leaves pixels that
	// still read back cleanly and would report that radar's values under a
	// cursor anywhere. The next single-radar load redraws it.
	$effect(() => {
		void activeRadars;
		// A moment the radar does not publish leaves the previous
		// moment's pixels held, and they read back cleanly. XSCW answers
		// for Reflectivity and 404s for RhoHV, so switching to it would
		// have reported reflectivity under whatever scale RhoHV draws.
		// Dropping on the change costs one reload of a frame that is in
		// the browser cache.
		const moment = currentMoment;
		const stale = moment !== heldMoment;
		heldMoment = moment;
		// A radar that went off keeps no frame. Its pixels still read
		// back cleanly and would answer under a cursor anywhere in its
		// box, long after it stopped being on screen.
		for (const id of [...radarSamplers.keys()]) {
			if (stale || !activeRadars.includes(id)) {
				radarSamplers.get(id)?.sampler.clear();
				radarSamplers.delete(id);
			}
		}
		bumpRadarFrames();
		// The lone-radar frame is dropped when there is no lone radar, or
		// when it belongs to a different one. Read untracked, because the
		// branch below writes it and an effect that depends on what it
		// writes reruns until Svelte gives up on it.
		const held = untrack(() => readoutFrame);
		if (activeRadars.length !== 1
			|| (held && held.radar !== activeRadars[0])) {
			sampler.clear();
			readoutFrame = null;
			readoutValue = null;
			readoutAt = null;
		}
	});

	// The ramp the legend draws.
	//
	// The imagery on top decides it, the same rule the readout reads by.
	// The composite and the radars sit in one band under the markers, and
	// the one added last draws over the rest, so a radar turned on after
	// the composite is on top and its scale is the one drawn (Joseph,
	// 2026-11-23). With no radar above it, the composite's. Until
	// 2026-11-21 no product had a measured ramp and the legend stayed off
	// over a composite, which is the view the console opens on.
	const activeRamp = $derived.by(() => {
		if (composite === 'none') return radarsRamp;
		void overlayOrderAt;
		const over = new Set([...drawnRadars.map(radarLayerId), 'tilt-overlay-layer']);
		if (radarsRamp && map && anyAbove(map.getLayersOrder(), 'comp-overlay-layer', over)) {
			return radarsRamp;
		}
		return compositeRamp;
	});

	// The one scale the radars (or a tilt) on screen share, or null.
	const radarsRamp = $derived.by(() => {
		if (activeRadars.length === 0) return null;
		// A tilt is radar-display's frame, not Chivo's: uncorrected
		// reflectivity over -35 to 80, a different velocity table, and a
		// RhoHV the Chivo tree does not publish for these radars.
		if (tiltEngaged && tiltRadarMeta) {
			const tiltMoment = tiltSourceFor(currentMoment);
			if (tiltMoment) return tiltRampFor(tiltRadarMeta.id, tiltMoment);
		}
		// Every active radar, not just a single one. The X-band radars
		// paint one moment from one table, so two of them on screen have
		// one scale and refusing to draw it took the legend and the
		// readout away for the ordinary case of watching two radars at
		// once. Where they disagree, as the C-band does on ZDR and
		// PhiDP, there is no one scale to draw and the answer is still
		// nothing.
		// Only the radars drawing this moment. A NEXRAD site left on under
		// Velocity has no prefix and draws nothing, and counting it would
		// take the X-bands' velocity legend away.
		const ramps = activeRadars.filter(drawsMoment).map((radar) => {
			const prefix = prefixFor(momentPrefixes, radar, currentMoment);
			return prefix ? rampFor(radar, prefix) : null;
		});
		const first = ramps[0];
		if (!first) return null;
		return ramps.every((r) => r === first) ? first : null;
	});

	// ---- per-elevation tilt (single-radar inspector, Phase 1) -------------
	// radar-display only carries 3 of our 5 moments. Map the shared ones;
	// Zdr + ΦDP have no tilt source (null → tab disabled while tilt is on).
	// Keyed by the display name rather than the API label, so the two
	// spellings of each polarimetric moment resolve the same way. Zdr and
	// ΦDP have no tilt source at all, so they are absent and read as null.
	const TILT_SOURCE: Record<string, string> = {
		'Reflectivity': 'reflectivity',
		'Velocity': 'velocity',
		'Correlation Coef': 'copolarcorrelation'
	};
	/** The radar-display moment for one of ours, or null when it has none. */
	function tiltSourceFor(moment: Moment): string | null {
		return TILT_SOURCE[momentDisplay(moment).full] ?? null;
	}
	// 0 = off (radarca single-tilt overlay). 1..4 = radar-display elevation
	// folder. Only takes effect when exactly one X-band radar is active.
	let tiltEl = $state(0);
	// Reactive view of the tilt eligibility, consumed by the panel UI.
	const tiltRadarMeta = $derived.by(() => singleTiltRadar());
	const tiltEngaged = $derived(tiltEl >= 1 && !!tiltRadarMeta);
	/** The moments the selected radars have, which are the ones to offer. */
	const shownMoments = $derived.by(() => momentsInView(MOMENTS, momentPrefixes, activeRadars,
		tiltEngaged ? (key) => tiltSourceFor(key as Moment) !== null : null));
	// A selection that doesn't have the current moment would show an empty map
	// with no button lit, so it goes to one the selection has.
	$effect(() => {
		if (shownMoments.length === 0) return;
		if (shownMoments.some((m) => m.key === currentMoment)) return;
		currentMoment = defaultMoment(shownMoments) ?? currentMoment;
	});

	// time controls — owned by MapView, drive composite overlay frame
	interface Step {
		i: number; ts: string | null; imageName: string;
		day: string; date: string; time: string;
		/** What identifies the step's picture, where the backend says. */
		frame?: string | null;
	}
	let steps = $state<Step[]>([]);
	let stepIdx = $state(-1);
	/**
	 * Which composite `steps` describes, or '' when it came from somewhere
	 * else (radars, NEXRAD, tilt).
	 *
	 * `composite` changes the instant the picker is used, while the step list
	 * only catches up when loadComposite's fetch returns. Anything reading
	 * both has to know whether they agree yet.
	 */
	let stepsFor = $state('');
	let playing = $state(false);
	/** The frame time the imagery on screen is at, which can lag stepIdx. */
	let paintedTs = $state<string | null>(null);
	/** Whether the composite's picture for that time could not be loaded. */
	let pictureMissing = $state(false);
	/** Whether each step's frames are downloaded, for the strip. */
	let readySteps = $state.raw<boolean[]>([]);
	/** The step the map shows, or the one it is going to before it shows any. */
	const shownIdx = $derived.by(() => {
		const at = paintedTs === null ? -1 : steps.findIndex((s) => s.ts === paintedTs);
		return at >= 0 ? at : stepIdx;
	});
	/**
	 * The step the strip marks.
	 *
	 * During playback it is the one on screen, so the marker never runs
	 * ahead of the picture. Otherwise it is the one the reader chose, so the
	 * marker stays under the pointer that drags it.
	 */
	const stripIdx = $derived(playing ? shownIdx : stepIdx);
	// Persisted, unlike `playing`. A speed is a preference; a running loop
	// on arrival is not, which is why the saved prefs never restore one.
	let playSpeed = $state(DEFAULT_SPEED);
	let activity = $state<number[]>([]);     // non-empty pixel fraction per step
	// === Stale-composite guard ===
	//
	// The CoSMoS hydro products (water_depth / water_level / max_water_*)
	// froze upstream at a 2026-07-07 forecast run and never resumed. The
	// water_* images have since 404'd, which is self-evident on screen — but
	// max_water_* still serve a perfectly good PNG that is over 50 days old,
	// and the map would happily draw it as if it were current inundation.
	// That is the dangerous case: stale data that looks live.
	//
	// Whether a product counts as stale is L1's question, or LB1's where radarca
	// isn't read, and `staleProducts` below carries the answer. The banner used to decide for itself,
	// with one threshold of 3 hours for every product, while the backend holds a
	// per-product `max_freshness_s` spanning 360 s for the composites to 90,000 s
	// for max_water_*. A 250-to-1 range behind a single number is wrong in both
	// directions: max_water_depth raised the banner at 3 h against a 25 h
	// expectation, with L1 reporting pass beside it, and a composite whose feed
	// had died stayed unmarked for three hours against a 6-minute expectation.
	// The second is the failure this guard exists to catch.
	//
	// Taking L1's verdict rather than a copy of its thresholds also keeps the
	// banner and the picker's "not updating" mark from contradicting each other,
	// since both now read the same row. Nothing is drawn when L1 has no row for
	// the product yet, which is the quiet answer rather than a guessed one.
	//
	// The age below stays, as the text the banner shows once it is raised.
	// Forecast products legitimately carry FUTURE steps, so a negative age is
	// normal and is reported as such rather than suppressed.

	// parseStepTs reads the API's unmarked timestamps as UTC rather than as
	// the viewer's local time. See $lib/gaugeSeries for why that matters.
	// The scrubber labels are unaffected: `day`, `date` and `time` come
	// formatted from the backend and are never re-parsed here.
	const compositeAgeH = $derived.by(() => {
		if (composite === 'none' || steps.length === 0) return null;
		// The list can still describe the product that was selected a moment
		// ago, because `composite` changes on click while loadComposite is
		// still fetching. Reporting that one's age under this one's name is
		// how a fresh product got a "not current" banner that a reload
		// cleared, and the slower the upstream the longer it showed.
		if (stepsFor !== composite) return null;
		const ts = steps
			.map((s) => (s.ts ? parseStepTs(s.ts) : NaN))
			.filter((n) => !Number.isNaN(n));
		if (ts.length === 0) return null;
		return (Date.now() - Math.max(...ts)) / 3_600_000;
	});

	function humanAge(h: number): string {
		if (h >= 48) return `${Math.floor(h / 24)} days`;
		if (h >= 2) return `${Math.floor(h)} hours`;
		return `${Math.max(1, Math.round(h * 60))} min`;
	}

	// Marks options in the composite picker too, so a stale one is visible
	// BEFORE it is selected.
	const staleProducts = $derived(unhealthyProducts(sentinel.rollup?.stages));

	/** Declared after staleProducts, which it reads. See the guard above. */
	const compositeStale = $derived(
		composite !== 'none' && !!staleProducts[composite]
	);

	const stepLabel = $derived(
		stripIdx >= 0 && stripIdx < steps.length
			? `${(steps[stripIdx].day || '').toUpperCase()} ${steps[stripIdx].date || ''}  ${steps[stripIdx].time || ''}`
			: ''
	);

	// Radars currently overlaid on the map. Includes X-bands and CBAND
	// (clickable kinds). NEXRAD radars have no per-radar scan endpoint.
	// Array (not Set) because Svelte 5 $state reliably re-triggers on array
	// re-assignment but is finicky with Set replacement.
	let activeRadars = $state<string[]>([]);

	// The map's home view. Shared by first load and by Reset, so the two
	// cannot drift apart.
	//
	// These are AQPI's tuned values and remain the fallback. A profile that
	// watches a different network supplies its own over /api/version, resolved
	// in onMount BEFORE the map is constructed — XQPI watches one radar in
	// Pasadena, 375 km outside both AQPI extents, so opening here would put
	// its only radar off-screen. See $lib/site.
	const FALLBACK_HOME: HomeView = { center: [-122.6, 37.95], zoom: 7.2 };
	let home = $state<HomeView>(FALLBACK_HOME);
	// Which regional overlays this deployment has data for. AQPI's three
	// geographic ones are all Northern California; a profile without them
	// should not offer a toggle that silently does nothing.
	let overlays = $state<readonly Overlay[]>(ALL_OVERLAYS);
	const hasOverlay = (o: Overlay) => overlays.includes(o);
	// Names the per-profile burn-scar asset. Validated in $lib/site against a
	// slug pattern, so it is safe to interpolate into a path here. Empty
	// until /api/version answers, and stays empty if it never names a
	// profile, which loadBurnScars treats as "draw nothing".
	let siteProfile = $state('');
	/** Can this composite be put on the map at all? */
	function placeable(id: string): boolean {
		if (id === 'none') return true;
		return compExtent ? id in compExtent : id in COMP_EXTENT;
	}
	function firstPlaceable(): Composite {
		if (!compExtent) return 'comp_ref';
		const first = Object.keys(compExtent)[0];
		return (first ?? 'none') as Composite;
	}
	// One box for every composite, when the profile supplies it; otherwise the
	// per-product COMP_EXTENT table below, which is AQPI's and is sourced.
	let compExtent = $state<Record<string, Extent> | null>(null);
	// True when that box is an assumption rather than surveyed corners. Shown
	// on the map: a guessed overlay is pixel-for-pixel as convincing as a
	// sourced one, and a QPE layer off by kilometres attributes rain to the
	// wrong watershed.
	let compExtentProvisional = $state<readonly string[]>([]);
	// What this deployment is. Drives the header, the page title and the tilt
	// control, which were all hard-coded to AQPI.
	let siteName = $state('AQPI Sentinel');
	// Blank until /api/version answers. See the note on FALLBACK_SOURCE.
	let dataSource = $state('');
	let hasRadarca = $state(true);
	/** Whether frames come off a mount, so a whole loop may be loaded ahead. */
	let hasMount = $state(false);
	let hasRadarDisplay = $state(true);
	const tiltTitle = $derived(
		`Processed scan is the backend's own frame for this radar${
			hasRadarca ? ', the one RadarCA also shows' : ''}, with corrected reflectivity. `
		+ 'An elevation shows radar-display\'s raw sweep at that angle, uncorrected, '
		+ 'and drives the time strip on its 7-frame loop.');
	// The products this deployment publishes, when its ids are not the ones
	// COMPOSITE_GROUPS below knows. Null keeps that table.
	let siteProducts = $state<Product[] | null>(null);

	// --- persisted map settings -------------------------------------------
	// Restored on mount, saved on change, cleared by Reset. Playback position
	// and `playing` are deliberately excluded: restoring a scrubber to a
	// timestamp that has scrolled out of the window shows stale weather, and
	// auto-playing on arrival is hostile.
	let prefsReady = $state(false);

	function prefsVocabulary() {
		return {
			radars: radars.map((r) => r.id),
			// The profile's own ids when it supplies them, exactly as
			// `placeable` resolves them. Reading COMP_EXTENT here described
			// AQPI on every deployment, so XQPI accepted a stored `comp_ref`
			// as valid and restored a product it cannot place.
			composites: Object.keys(compExtent ?? COMP_EXTENT),
			moments: MOMENTS.map((m) => m.key)
		};
	}

	function applyPrefs(p: ReturnType<typeof loadPrefs>) {
		composite       = p.composite as Composite;
		currentMoment   = p.moment as Moment;
		nexradSitesOn   = p.nexradSites;
		// isNexrad needs the radar list, so the first pass, before it loads,
		// keeps every id and the second pass drops the hidden ones.
		activeRadars    = p.nexradSites ? [...p.activeRadars]
			: p.activeRadars.filter((id) => !isNexrad(id));
		nexradEnabled   = p.nexrad;
		layerOpacity    = normalizeOpacities(p.layerOpacity, p.opacity);
		watershedsOn    = p.watersheds;
		riversOn        = p.rivers;
		reservoirsOn    = p.reservoirs;
		terrainOn       = p.terrain;
		streamGaugesOn  = p.streamGauges;
		burnScarsOn     = p.burnScars;
		camerasOn       = p.cameras;
		burnScarYears   = p.burnScarYears;
		tiltEl          = p.tiltEl;
		playSpeed       = normalizeSpeed(p.playSpeed);
		// Camera is deliberately NOT applied here. On mount the map is
		// constructed at the saved camera instead (no visible snap), and Reset
		// moves it explicitly. Calling jumpTo from here would also fire during
		// the pre-radar-list pass, when `map` does not exist yet.
	}

	function currentPrefs() {
		const c = map?.getCenter();
		return {
			composite, moment: currentMoment, activeRadars: [...activeRadars],
			nexrad: nexradEnabled, nexradSites: nexradSitesOn, opacity: overlayOpacity,
			layerOpacity: { ...layerOpacity },
			watersheds: watershedsOn, rivers: riversOn, reservoirs: reservoirsOn,
			terrain: terrainOn, streamGauges: streamGaugesOn,
			burnScars: burnScarsOn, burnScarYears, cameras: camerasOn, tiltEl, playSpeed,
			camera: c && map
				? { lng: c.lng, lat: c.lat, zoom: map.getZoom(),
				    bearing: map.getBearing(), pitch: map.getPitch() }
				: null
		};
	}

	// One writer for the whole blob. Gated on prefsReady so the empty state
	// during mount cannot overwrite what we are still in the middle of
	// restoring — without that gate, opening the page erases your settings.
	$effect(() => {
		void composite; void currentMoment; void activeRadars; void nexradEnabled;
		void nexradSitesOn;
		void layerOpacity; void watershedsOn; void riversOn; void reservoirsOn;
		void terrainOn; void streamGaugesOn; void tiltEl;
		void burnScarsOn; void burnScarYears; void camerasOn; void playSpeed;
		if (!prefsReady || !isPrimary) return;
		savePrefs(currentPrefs());
	});

	function resetMapSettings() {
		const d = clearPrefs(prefsVocabulary());
		applyPrefs(d);
		if (map) map.jumpTo({ center: home.center, zoom: home.zoom, bearing: 0, pitch: 0 });
	}
	const isActive = (id: string) => activeRadars.includes(id);

	const styleUrl = () => basemapUrl(theme.resolved);
	// The projection, the 5-minute snap and the GetMap builder live in
	// $lib/map/nexrad, where a runner can reach them. Both the TIME rule and
	// the Mercator latitude term look right while being wrong, and neither
	// shows in a screenshot.
	const nexradUrlFor = (timeIso: string | null) =>
		nexradImageUrl(nexradExtent, timeIso);

	const EXTENT_LARGE = { west: -124.005, east: -121.195, south: 36.5, north: 39.505 };
	const EXTENT_BAY = { west: -122.6427, east: -121.8509, south: 37.33298, north: 38.34444 };
	// Radar + forecast composites use the regional X-band extent.
	// CoSMoS coastal-storm-modeling products (water_depth, water_level,
	// max_water_*) cover only the Bay and use EXTENT_BAY — same picker,
	// the per-composite extent table here routes the right one through.
	const COMP_EXTENT: Record<Composite, typeof EXTENT_LARGE | null> = {
		none: null,
		qpe_15min:             EXTENT_LARGE,
		qpe_1hr:               EXTENT_LARGE,
		precip_rate_radar:     EXTENT_LARGE,
		comp_ref:              EXTENT_LARGE,
		comp_now:              EXTENT_LARGE,
		fcst_total_precip:     EXTENT_LARGE,
		fcst_total_precip_cum: EXTENT_LARGE,
		fcst_precip_rate:      EXTENT_LARGE,
		fcst_temp:             EXTENT_LARGE,
		water_depth:           EXTENT_BAY,
		water_level:           EXTENT_BAY,
		max_water_depth:       EXTENT_BAY,
		max_water_level:       EXTENT_BAY
	};

	/**
	 * The box the NEXRAD mosaic is requested and placed over.
	 *
	 * This was EXTENT_LARGE on every deployment, which is Northern
	 * California. XQPI's domain is -119.564..-117.0, 33.288..35.027, so the
	 * two boxes do not even touch: EXTENT_LARGE bottoms out at 36.5N against
	 * XQPI's 35.027N. Turning NEXRAD on at the XQPI deployment fetched a mosaic over
	 * Sacramento and placed it 250 km off screen, which reads as a toggle
	 * that does nothing.
	 *
	 * Derived from the profile's own composite boxes rather than configured
	 * separately. On AQPI, EXTENT_LARGE already IS the comp_ref box, so this
	 * reproduces the Northern California request by construction. The union
	 * is taken because a profile may publish several products over different
	 * footprints, and the mosaic should cover all of them.
	 */
	const nexradExtent = $derived(
		unionExtent(Object.values(compExtent ?? {}), EXTENT_LARGE)
	);

	// MapLibre paint can't read CSS custom properties, so the verdict colors
	// come from $lib/palette, which is held to app.css by a test.
	const verdictColor = $derived.by(() => {
		const table = verdictColors(theme.resolved);
		return (status: string) => table[status] ?? table.skip;
	});

	// Per-status icon split: the center dot conveys the worst-case verdict
	// at a glance, the surrounding halo conveys the staleness mode.
	//   pass        → green / green   (UP)
	//   warn        → red   / yellow  (GHOST UP — data exists but stale)
	//   fail/error  → red   / red     (DOWN)
	//   skip        → muted / muted
	// User spec 2026-05-18: "center icon be red and the inner ring be yellow
	// for ghost states." This makes "is the radar actually broken?" answerable
	// from across the room.
	const radarCenterColor = $derived.by(() => {
		const table = verdictColors(theme.resolved);
		return (status: string) => {
			if (status === 'pass') return table.pass;
			if (status === 'warn' || status === 'fail' || status === 'error') return table.fail;
			return table.skip;
		};
	});
	const radarHaloColor = $derived.by(() => {
		const table = verdictColors(theme.resolved);
		return (status: string) => {
			if (status === 'pass') return table.pass;
			if (status === 'warn') return table.warn;
			if (status === 'fail' || status === 'error') return table.fail;
			return table.skip;
		};
	});

	// One verdict per radar. Where the deployment reads the filesystem, LB2
	// (volumes landing on disk) decides and LB3 (composite input) covers the
	// radars LB2 cannot see; radarca paints only where there is no backend row
	// at all. $lib/radarStatus holds the rule and the reasons.
	const radarVerdictMap = $derived(radarVerdicts(sentinel.rollup?.stages));
	const radarStatus = $derived(radarStatusByTarget(sentinel.rollup?.stages));

	// What the panel header counts as on.
	//

	// The radars this pane draws and offers. The NEXRAD sites can be hidden
	// from the settings menu: their pins sit among the X-bands, and anyone
	// not using their imagery has three more rows and pins to read past.
	let nexradSitesOn = $state(true);
	const radarsShown = $derived(shownRadars(radars, nexradSitesOn));
	const nexradListed = $derived(radars.some((r) => r.kind === 'nexrad'));
	const selectableRadars = $derived(radarsShown.filter(isSelectable));
	const nexradSelectable = $derived(selectableRadars.some((r) => r.kind === 'nexrad'));

	/**
	 * Whether a radar publishes the moment on show.
	 *
	 * The NEXRAD plotter draws reflectivity only, and the scan route answers
	 * 400 for its other moments, so those radars stay selected but undrawn
	 * until reflectivity is back. Every radar draws until /api/version has
	 * answered, as each did before the table existed.
	 *
	 * @param id The radar.
	 * @returns True when the radar has a prefix for the current moment.
	 */
	function drawsMoment(id: string): boolean {
		return momentPrefixes === null
			|| prefixFor(momentPrefixes, id, currentMoment) !== null;
	}
	const drawnRadars = $derived(activeRadars.filter(drawsMoment));

	/** Whether a radar is a NEXRAD site, which draws under the network's own. */
	function isNexrad(id: string): boolean {
		return radars.find((r) => r.id === id)?.kind === 'nexrad';
	}

	// What the Reference control reads. The composite and the radars have
	// controls of their own, so counting them here would report the same
	// layer twice on one bar.
	const referenceOnCount = $derived(
		(nexradEnabled ? 1 : 0)
		+ (watershedsOn ? 1 : 0) + (riversOn ? 1 : 0) + (reservoirsOn ? 1 : 0)
		+ (terrainOn ? 1 : 0)
		+ (streamGaugesOn ? 1 : 0) + (burnScarsOn ? 1 : 0) + (camerasOn ? 1 : 0)
	);

	// A, B, C. Past the third pane the letter falls back to the number,
	// which cannot happen while MAX_PANES is 3 but would otherwise print
	// "undefined" on a pane the day it does.
	const paneLetter = $derived('ABC'[pane] ?? String(pane + 1));

	const compositeMenuValue = $derived(
		composite === 'none' ? 'off' : productLabel(composite)
	);



	// Hover tooltip for radar pins — name + scan elevations + range.
	// Created on mouseenter, removed on mouseleave. closeButton off since
	// it's transient. Reuses the theme-aware .maplibregl-popup-content CSS.
	let radarHoverPopup: maplibregl.Popup | null = null;

	/**
	 * Every stage's reading for one radar, with the pin's own row brightened.
	 *
	 * The pin collapses to one color, which is what a map needs and leaves the
	 * operator a question. A radar arriving on time and missing from the
	 * composite is green, and that reading is in the second row here.
	 */
	function radarStatusRowsHtml(r: RadarMeta): string {
		const rows = radarStageReadings(sentinel.rollup?.stages, r.id);
		if (!rows.length) {
			return '<div class="gauge-muted">no stage reports this radar</div>';
		}
		const decided = radarVerdictMap[r.id]?.from ?? 'none';
		const body = rows
			.map((row) => {
				const pin = row.stage === decided ? ' radar-pop-pin' : '';
				return `<span class="radar-pop-row${pin}">`
					+ `<i class="radar-pop-dot" style="background:${verdictColor(row.status)}"></i>`
					+ `<span class="radar-pop-src">${row.subject}</span> ${row.status}</span>`;
			})
			.join('');
		return `<div class="radar-pop-rows">${body}</div>`;
	}

	function radarHoverHtml(r: RadarMeta): string {
		const rangeKm = Math.round(r.range_m / 1000);
		const scans =
			r.elevations && r.elevations.length
				? `<div><span class="gauge-muted">scans:</span> ${r.elevations
						.map((e) => (Number.isInteger(e) ? e.toFixed(1) : String(e)))
						.join(' ')}°</div>`
				: '';
		return `
			<div class="radar-pop">
				<div class="radar-pop-title">${r.name} · ${r.id}</div>
				${radarStatusRowsHtml(r)}
				${scans}
				<div><span class="gauge-muted">range:</span> ${rangeKm} km</div>
			</div>`;
	}
	function showRadarHover(e: maplibregl.MapMouseEvent & { features?: maplibregl.MapGeoJSONFeature[] }) {
		if (!map || !e.features || !e.features.length) return;
		const id = (e.features[0].properties as { id: string }).id;
		const r = radars.find((x) => x.id === id);
		if (!r) return;
		radarHoverPopup?.remove();
		radarHoverPopup = new maplibregl.Popup({
			closeButton: false,
			closeOnClick: false,
			offset: 12,
			className: 'radar-hover-popup'
		})
			.setLngLat([r.lon, r.lat])
			.setHTML(radarHoverHtml(r))
			.addTo(map);
	}
	function hideRadarHover() {
		radarHoverPopup?.remove();
		radarHoverPopup = null;
	}

	// Markers and rings come from $lib/radarGeo, which the dashboard locator
	// has used since it was written. This file kept its own copy of the same
	// geometry, including a second `radarExtent`, and the module's own
	// docstring named that as the duplication to end here.
	//
	// The colors stay on this side. The locator resolves theme differently
	// and neither surface should adopt the other's palette, which is why the
	// module takes a paintFor callback rather than a table.
	const radarPaint = (status: string) => ({
		// The legacy single color, still read by range-fill and range-stroke.
		verdict: verdictColor(status),
		// Split: the dot carries the worst-case verdict, the halo staleness.
		center: radarCenterColor(status),
		halo: radarHaloColor(status)
	});
	const statusForRadar = (id: string) => radarStatusOf(radarStatus, id);

	const pointsGeo = () => radarPointsGeo(radarsShown, statusForRadar, radarPaint, isActive);
	const rangesGeo = () => radarRangesGeo(radarsShown, statusForRadar, radarPaint, isActive);

	/**
	 * Show or hide the NEXRAD sites in this pane.
	 *
	 * Hiding drops them from the selection too, since imagery for a radar
	 * with no pin and no row would be a layer nothing on screen accounts for.
	 *
	 * @param on Whether the sites are shown.
	 */
	function setNexradSites(on: boolean): void {
		nexradSitesOn = on;
		if (!on && activeRadars.some(isNexrad)) {
			activeRadars = activeRadars.filter((id) => !isNexrad(id));
			refreshRadarOverlays();
		}
		syncBaseSources();
	}

	function syncBaseSources() {
		if (!map?.getSource('radars')) return;
		(map.getSource('radars') as maplibregl.GeoJSONSource).setData(pointsGeo());
		(map.getSource('ranges') as maplibregl.GeoJSONSource).setData(rangesGeo());
	}

	// Synthesize a step list for NEXRAD-only play. Each step ts feeds the
	// nexradImageUrl TIME param. n0q-t publishes frames on each 5-min mark
	// but has ~5 min of upstream lag — asking for the current 5-min mark
	// returns blank/stale on a fresh frame which manifests as a flash
	// every cycle on playback. We therefore back the latest frame off by
	// `NEXRAD_LAG_MS` before snapping, and the "live" position (stepIdx ==
	// last) renders the latest published frame rather than the in-flight
	// one.
	const NEXRAD_LAG_MS = 6 * 60_000;
	function synthesizeNexradSteps(): Step[] {
		const out: Step[] = [];
		const now = Date.now();
		// Snap "now - lag" down to the previous 5-min mark to be sure the
		// requested frame already exists upstream.
		const latest = now - NEXRAD_LAG_MS;
		const snapped = latest - (latest % 300_000);
		const COUNT = 18;     // 18 frames × 5 min = 90 min span
		for (let i = COUNT - 1; i >= 0; i--) {
			const d = new Date(snapped - i * 300_000);
			out.push({
				i: COUNT - 1 - i,
				ts: d.toISOString(),
				imageName: '',
				day:  d.toUTCString().slice(0, 3).toUpperCase(),
				date: d.toISOString().slice(0, 10),
				time: d.toISOString().slice(11, 19)
			});
		}
		return out;
	}

	// Pick the playback driver radar: first active radar whose upstream
	// manifest comes back non-empty. Resolves the "selecting All/X-Band
	// doesn't activate playback" report when the alphabetically-first radar
	// happens to be the down one with 0 historical scans. Returns
	// {steps, idx} or null if every active radar is empty.
	async function loadStepsFromAnyActiveRadar(): Promise<{ steps: Step[]; idx: number } | null> {
		// Shared timebase across ALL active radars rather than whichever one
		// answered first. Radars scan on independent cadences and phases, so
		// driving the scrubber from a single radar left every other one
		// permanently snapped to a nearby frame — including at the newest
		// step, where a radar that had just published sat a frame behind.
		// See $lib/radarTimeline for the merge rule.
		const drawn = drawnRadars;
		const merged = await buildSharedTimeline(drawn, currentMoment);
		if (!merged) return null;
		// The activity sparkline is a single trace, so it follows the first
		// active radar; it is indicative rather than per-radar.
		if (drawn.length > 0) {
			loadActivity(`radar=${drawn[0]}&moment=${encodeURIComponent(currentMoment)}`);
		}
		return { steps: merged.steps as Step[], idx: merged.idx };
	}

	/**
	 * Serialises step loads. Each call takes a ticket and drops its results if
	 * a later call has started, so a slow response for the product the user
	 * has already moved on from cannot overwrite the current one. Switching
	 * products twice in quick succession used to leave whichever request
	 * finished last in charge, which on a slow upstream was the earlier one.
	 */
	let stepsToken = 0;

	/**
	 * Reload the step list on a timer, keeping the operator where they are.
	 *
	 * The list is otherwise built once per selection change and never again,
	 * so an open page's timeline stops at whatever the newest frame was when
	 * it loaded. Measured against the deployed instance: the scrubber read
	 * 22:14 for eight minutes while the API advanced to 22:22, and only a
	 * reload moved it. That is a map quietly showing an older frame the
	 * longer it is left open, which is the one thing it must not do.
	 *
	 * Parked on a step means parked on that TIMESTAMP, not that index: new
	 * frames arrive at the live end and shift the indices under it.
	 *
	 * A playing loop is refreshed too, and goes on from the frame it is at.
	 * Left alone, a loop on a wall display would repeat the hour it was
	 * started in for as long as it ran.
	 */
	async function refreshStepsInPlace(): Promise<void> {
		await loadComposite({ keepPosition: true });
	}

	async function loadComposite(opts: { keepPosition?: boolean } = {}): Promise<void> {
		const token = ++stepsToken;
		const keep = opts.keepPosition === true;
		// A background reload must not stop playback or wipe the activity
		// trace; only a real selection change means those are now wrong.
		if (!keep) {
			stopPlay();
			activity = [];
		}
		// Tilt mode owns the scrubber when engaged — its 7 radar-display
		// frames replace the radarca/composite step list. Highest priority.
		if (tiltEngaged) {
			const r = singleTiltRadar();
			const tiltMoment = tiltSourceFor(currentMoment);
			if (r && tiltMoment) {
				try {
					const resp = await fetch(
						`/api/upstream/tilt_steps?radar=${r.id}&el=${tiltEl}&moment=${tiltMoment}`
					);
					const j = await resp.json();
					if (token !== stepsToken) return;
					_tiltGeo = { lon: j.center[0], lat: j.center[1], range_km: j.range_km };
					const frames = (j.steps ?? []) as { frame: number; ts: string }[];
					// radar-display frame 0 = newest. Order oldest→newest so the
					// rightmost scrubber position (steps[last]) is the live frame.
					const ordered = [...frames].sort((a, b) => b.frame - a.frame);
					setSteps(ordered.map((f, idx) => tiltStep(f.frame, f.ts, idx)), '');
					stepIdx = steps.length - 1;
				} catch {
					// A refresh that fails leaves the list it was refreshing.
					if (token !== stepsToken || keep) return;
					_tiltGeo = null;
					setSteps([], '');
					stepIdx = -1;
				}
			}
			settleOnStep(keep);
			return;
		}
		_tiltGeo = null;
		if (composite !== 'none') {
			// Captured before the await: `composite` can change while this is
			// in flight, and the list has to be labelled with what it actually
			// describes rather than with whatever is selected when it lands.
			const want = composite;
			try {
				// The unit goes on the step list as well as on the frames.
				// A millimeter manifest lists different frames at different
				// times, so mixing the two picks a step by an index that
				// means something else.
				const wantUnit = frameUnit;
				const r = await fetch(apiUrl(compositeStepsPath(want, wantUnit)));
				if (!r.ok) throw new Error(`HTTP ${r.status}`);
				const j = await r.json();
				if (token !== stepsToken) return;
				setSteps(j.steps as Step[], want);
				stepIdx = j.current_idx ?? steps.length - 1;
			} catch {
				if (token !== stepsToken || keep) return;
				setSteps([], want);
				stepIdx = -1;
			}
			loadActivity(`product_id=${want}`);
		} else if (activeRadars.length > 0) {
			const found = await loadStepsFromAnyActiveRadar();
			if (token !== stepsToken) return;
			if (found) {
				setSteps(found.steps, '');
				stepIdx = found.idx;
			} else if (keep) {
				return;
			} else {
				setSteps([], '');
				stepIdx = -1;
			}
		} else if (nexradEnabled) {
			// NEXRAD-only mode: no composite, no radars — synthesize the
			// step list from NEXRAD's 5-min frame cadence so the operator
			// gets a working playback control instead of a dead scrubber.
			setSteps(synthesizeNexradSteps(), '');
			stepIdx = steps.length - 1;
			activity = [];
		} else {
			setSteps([], '');
			stepIdx = -1;
		}
		settleOnStep(keep);
	}

	/**
	 * Show the frame a newly loaded step list calls for.
	 *
	 * @param keep Whether the list only replaces an older one, so the reader
	 *     stays at the same time. A playing loop then goes on by itself, and a
	 *     frame it is loading is still the right one, since frames go by time.
	 */
	function settleOnStep(keep: boolean): void {
		if (keep) restorePosition();
		if (!keep || !playing) void syncAllToStep();
	}

	/**
	 * Where the reader was in the list that `setSteps` replaced last.
	 *
	 * Noted at the moment of the swap. A loop plays on while the new list
	 * loads, and a place noted before the request would send it back.
	 */
	let _leftAt: { wasLive: boolean; ts: string | null } = { wasLive: true, ts: null };

	/** Put the scrubber back where it was after a background reload. */
	function restorePosition(): void {
		if (steps.length === 0) {
			stepIdx = -1;
			return;
		}
		// At the live end, stay at the live end: that is a request for "the
		// newest frame", so it should follow the newest frame.
		if (_leftAt.wasLive || !_leftAt.ts) {
			stepIdx = steps.length - 1;
			return;
		}
		const same = steps.findIndex((s) => s.ts === _leftAt.ts);
		// A held frame that has aged out of the window is gone, so fall back
		// to the oldest frame still available rather than jumping to live,
		// which would look like the map had decided to move on by itself.
		stepIdx = same >= 0 ? same : 0;
	}

	/** How many steps the last list lost to a repeated timestamp. */
	let stepsDropped = $state(0);

	/**
	 * Replace the step list and say which composite it describes.
	 *
	 * Paired so the two cannot drift: anything reading an age off `steps` has
	 * to know whether the list belongs to the product now selected.
	 *
	 * @param next The new step list.
	 * @param forProduct The composite id it describes, or '' for any other
	 *     source (radars, NEXRAD, tilt).
	 */
	function setSteps(next: Step[], forProduct: string): void {
		const tidy = orderSteps(next);
		stepsDropped = tidy.dropped;
		if (tidy.dropped > 0) {
			console.warn(
				`${forProduct || 'this source'} published ${next.length} steps `
				+ `holding ${tidy.steps.length} distinct times`);
		}
		_leftAt = {
			wasLive: !playing && stepIdx >= steps.length - 1, ts: steps[stepIdx]?.ts ?? null
		};
		steps = tidy.steps;
		stepsFor = forProduct;
		// A link asked for a time, not a step. Matched once, against the
		// first list that arrives, and then forgotten, so a later refresh
		// does not drag the reader back to where the link pointed.
		if (_linkTs !== null) {
			const at = stepForTime(next, _linkTs, STEP_TOLERANCE_MS);
			_linkTs = null;
			if (at !== null) stepIdx = at;
		}
	}

	let activityToken = 0;
	async function loadActivity(qs: string) {
		const token = ++activityToken;
		try {
			const r = await fetch(`/api/upstream/activity?${qs}`);
			if (token !== activityToken) return;
			const j = await r.json();
			activity = (j.steps as { activity: number }[]).map((s) => s.activity);
		} catch {
			if (token === activityToken) activity = [];
		}
	}

	/**
	 * A layer's swap, loaded and ready, held until the whole frame is.
	 *
	 * The prepare* functions below return one of these rather than swapping
	 * as soon as their own image decodes. Each layer used to apply the moment
	 * it was ready, so a step appeared on screen in pieces: measured during
	 * playback with six radars, 65% of frames landed in two or more visible
	 * stages up to 232 ms apart, against 30% at one radar. The cadence was
	 * never the problem (3-4% of the intended interval, nothing dropped); the
	 * reassembly inside each frame was.
	 */

	/** Where the selected composite sits on the ground, or null when it has no place. */
	function compositeExtent(): Extent | null {
		// The profile's box replaces the per-product table wholesale: its
		// product ids are not AQPI's, so a lookup would miss and silently draw
		// nothing. `composite === 'none'` still means no overlay.
		if (composite === 'none') return null;
		return compExtent?.[composite] ?? (compExtent ? null : COMP_EXTENT[composite]);
	}

	/**
	 * The composite's frame at one step.
	 *
	 * Null while the step list still describes the product selected before.
	 * An index into that list would fetch some other time's frame.
	 *
	 * @param i The step.
	 * @returns The frame, or null when there is none.
	 */
	function compositeRefAt(i: number): FrameRef | null {
		const s = steps[i];
		if (!s || stepsFor !== composite || !compositeExtent()) return null;
		const frame = {
			product: composite, step: i, ts: s.ts, frame: s.frame, unit: frameUnit
		};
		return { key: compositeKey(frame), url: apiUrl(compositeImagePath(frame)) };
	}

	/** Take the composite off the map, with the reading it answered for. */
	function dropComposite(): void {
		compFrame = null;
		compSampler.clear();
		frameStore().release(slotOf('composite'));
		if (!map) return;
		if (map.getLayer('comp-overlay-layer')) {
			map.removeLayer('comp-overlay-layer');
			bumpOverlayOrder();
		}
		if (map.getSource('comp-overlay')) map.removeSource('comp-overlay');
	}

	let _compositeToken = 0;
	/** The composite frame the map's source was given last. */
	let _appliedComposite: string | null = null;
	/**
	 * Load the composite's frame for the current step.
	 *
	 * @returns Its swap, or null when there is nothing to change.
	 * @throws When the frame cannot be loaded.
	 */
	async function prepareComposite(): Promise<FrameApply | null> {
		if (!map || !styleReady) return null;
		const myToken = ++_compositeToken;
		const isCurrent = () => myToken === _compositeToken && !!map && styleReady;
		const e = compositeExtent();
		if (!e || (stepIdx < 0 && stepsFor === composite)) return dropComposite;
		const ref = compositeRefAt(stepIdx);
		if (!ref) return null;
		const held = { extent: e, product: composite, unit: frameUnit, key: ref.key };
		const coords = extentCorners(e);
		const frame = await frameStore().request(slotOf('composite'), ref);
		if (!isCurrent()) return null;
		const url = sourceUrl(ref);
		return () => {
			if (!map) return;
			frameStore().show(slotOf('composite'), ref.key);
			// Held for the readout in the same tick as the swap, so the
			// number under the cursor is never a step ahead of the picture.
			compFrame = compSampler.hold(sampled(frame)) ? held : null;
			bumpRadarFrames();
			if (ref.key === _appliedComposite && map.getLayer('comp-overlay-layer')) return;
			_appliedComposite = ref.key;
			const src = map.getSource('comp-overlay') as maplibregl.ImageSource | undefined;
			if (src && typeof src.updateImage === 'function') {
				src.updateImage({ url, coordinates: coords });
			} else {
				if (map.getLayer('comp-overlay-layer')) map.removeLayer('comp-overlay-layer');
				if (map.getSource('comp-overlay')) map.removeSource('comp-overlay');
				map.addSource('comp-overlay', { type: 'image', url, coordinates: coords });
				addOverlayBelowMarkers(map, {
					id: 'comp-overlay-layer',
					type: 'raster',
					source: 'comp-overlay',
					// refreshSheets may have run before this layer existed.
					layout: { visibility: compIsDraped() ? 'visible' : 'none' },
					// MapLibre's ImageSource.updateImage docs: a raster layer
					// fades a replaced image in unless this is 0. Every
					// overlay here swaps its image on each step.
					paint: { 'raster-opacity': layerOpacity.composite,
						'raster-fade-duration': 0 }
				});
				bumpOverlayOrder();
			}
		};
	}


	// ---- time-control actions ---------------------------------------------
	function stopPlay() {
		playing = false;
		// Retire the generation as well: a loop already awaiting a frame
		// checks this before scheduling the next one.
		_playLoopId++;
	}
	// `activity` is the per-step non-empty-pixel fraction returned from
	// /api/upstream/activity. Dead-still steps (activity ≈ 0) carry no info
	// for the user but cost a full image fetch + decode round. In play mode
	// we skip them — capped to avoid jumping past everything when the whole
	// timeline is quiet.
	// The skip rule lives in $lib/map/playback, where a runner reaches it.
	// A short all-blank list parks on the current frame there, which is how
	// it has always behaved; see the module's own note.
	const _nextInterestingStep = (from: number) =>
		nextInterestingStep(from, steps.length, activity);
	/**
	 * How long a frame stays on screen before the next one is requested.
	 *
	 * The interval used to grow by 180 ms per radar, on the reasoning that
	 * more layers need more time. Measurement says otherwise: at one, three
	 * and six radars the displayed cadence held to within 3-4% of its target
	 * and no frame ever ran late, so the penalty was buying nothing and cost
	 * six radars nearly half the playback speed (1.88 s a frame against
	 * 0.98 s at one radar).
	 *
	 * The loop now waits for the frame instead of guessing at it, so this is
	 * a dwell rather than a budget: the real interval is whichever is longer,
	 * this or the time the frame took to load.
	 */

	let _playLoopId = 0;
	/** How fast this pane's frames are coming, while any are missing. */
	const loadPace = new LoadPace();

	/**
	 * Advance the scrubber for as long as playback is on.
	 *
	 * Each pass awaits the whole frame before starting the dwell, so a slow
	 * frame delays the next one rather than being painted over by it. The
	 * previous setInterval fired on the clock whether or not the last frame
	 * had landed.
	 *
	 * @param id This loop's generation, to stop a superseded loop.
	 */
	async function runPlayLoop(id: number): Promise<void> {
		let failures = 0;
		// service loop: exits when `playing` goes false or a newer loop starts
		while (playing && id === _playLoopId) {
			const started = performance.now();
			if (steps.length === 0) return;
			stepIdx = _nextInterestingStep(stepIdx);
			const shown = await syncAllToStep();
			if (!playing || id !== _playLoopId) return;
			// A map that lost its context has asked for nothing, so nothing failed.
			failures = shown || !styleReady || !mapAlive() ? 0 : failures + 1;
			if (failures >= FAILURES_TO_SLOW) pictureMissing = true;
			// Read the speed each pass, so changing it takes effect on the
			// next frame rather than after the loop is stopped and started.
			const left = dwellAfter(failures,
				remainingDwell(started, performance.now(), steadyDwell(dwellFor(playSpeed),
					readyAhead(stepIdx, readySteps), readySteps.filter((r) => !r).length,
					loadPace.msPerFrame)));
			if (left > 0) {
				await new Promise<void>((resolve) => setTimeout(resolve, left));
			}
		}
	}

	function togglePlay() {
		if (playing) {
			stopPlay();
		} else {
			if (steps.length === 0) return;
			playing = true;
			void runPlayLoop(++_playLoopId);
		}
	}
	let _frameToken = 0;

	/**
	 * A frame that will not finish is not allowed to stall playback. The
	 * deadline only catches a genuinely stuck load, since a warm frame lands
	 * in well under a second and a cold one in a few.
	 */
	const PLAY_DEADLINE_MS = 8000;
	/** At rest there is no loop to hold up, and the downloads have their own limit. */
	const REST_DEADLINE_MS = 30_000;

	// The image overlays, as frame-barrier participants.
	//
	// They keep their bodies here rather than moving into layer modules,
	// because each reads a dozen pieces of this component's reactive state
	// (the step list, the moment, the active radars, the force-buster) and
	// passing all of it through a context would be the component wearing a
	// different name. What came out instead is the part that is genuinely
	// separable: the frame URLs and the image corners, in $lib/map/frames,
	// where a runner reaches the cache rules.
	//
	// `layers` and `sources` are empty because these never go through
	// applyLayers; they are rebuilt by the barrier, not by a toggle.
	const FRAME_MODULES: LayerModule[] = [
		{
			id: 'composite', layers: [], sources: [],
			build: () => Promise.resolve(),
			prepare: async (): Promise<FrameApply[]> => {
				const apply = await prepareComposite();
				return apply ? [apply] : [];
			}
		},
		{
			id: 'nexrad', layers: [], sources: [],
			build: () => Promise.resolve(),
			prepare: async (): Promise<FrameApply[]> => {
				const apply = await prepareNexrad();
				return apply ? [apply] : [];
			}
		},
		{
			id: 'radars', layers: [], sources: [],
			build: () => Promise.resolve(),
			prepare: () => prepareRadars()
		}
	];

	// What failed in the last frame, by participant id. Published by the
	// probe, so a frame that stopped loading shows in the visual capture.
	let frameErrors = $state<Record<string, string>>({});

	/**
	 * Load every layer for the current step, then swap them together.
	 *
	 * The barrier is the point. Each layer used to swap the moment its own
	 * image decoded, so one step arrived on screen in stages and the map
	 * showed a composite from step N beside a radar from step N-1 for up to
	 * 232 ms. Holding the swaps until all of them are ready costs nothing in
	 * cadence, because the loads already ran concurrently, and it removes the
	 * reassembly an operator was reading as jitter.
	 *
	 * A radar that fails contributes no swap and leaves its own imagery alone,
	 * so one bad frame cannot freeze the others. A composite that fails is the
	 * picture the time strip speaks for. Playback passes over that step, and at
	 * rest the composite comes off the map, since the last step's picture under
	 * this step's time would be a wrong map that looks right.
	 *
	 * @returns Whether the step is on screen.
	 */
	async function syncAllToStep(): Promise<boolean> {
		const token = ++_frameToken;
		// In tilt mode the scrubber drives the radar-display frames only —
		// composite/NEXRAD/per-radar run on a different (radarca) timebase,
		// so we don't try to align them. refreshTilt renders the frame;
		// when not engaged it tears the overlay down.
		if (tiltEngaged) return refreshTilt();
		if (!map) return false;
		const m = map;
		const painting = steps[stepIdx]?.ts ?? null;
		const alive = () => token === _frameToken && map === m && mapAlive() && styleReady;
		// The three participants go through the registry's barrier, so a
		// failed load is named rather than caught to null. The old shape
		// caught composite and NEXRAD to null and the radars to an empty
		// array, which made a frame that failed to fetch look exactly like a
		// layer with nothing to swap.
		const result = await prepareFrame(FRAME_MODULES, { map: m, alive },
			playing ? PLAY_DEADLINE_MS : REST_DEADLINE_MS);
		if (!alive()) return false;
		frameErrors = result.errors;
		const missing = result.late || 'composite' in result.errors;
		if (missing && playing) return false;
		const applies = [
			...result.applies,
			...(missing ? [dropComposite] : []),
			// What is actually on screen, as opposed to what the scrubber
			// says. The two came apart in compare mode and nothing reported
			// it, so this is published in `data-view` for the harness.
			() => { paintedTs = painting; pictureMissing = missing; }
		];
		// Through the page's gate when there is another pane, so the two
		// swap together. On its own this fires at once, since the gate
		// expects one. See $lib/map/frameGate.
		if (frameGate) {
			const gate = frameGate;
			await new Promise<void>((resolve) => {
				gate.arrive(pane, [...applies, resolve]);
				// A newer frame of this pane takes this one's place in the
				// gate, and then it never fires.
				setTimeout(resolve, 2 * GATE_WAIT_MS);
			});
		} else {
			for (const apply of applies) apply();
		}
		void refreshTilt();
		return true;
	}
	function stepMove(move: 'first' | 'last' | 'prev' | 'next') {
		stopPlay();
		stepIdx = stepTo(stepIdx, steps.length, move);
		syncAllToStep();
	}
	const stepFirst = () => stepMove('first');
	const stepLast = () => stepMove('last');
	const stepPrev = () => stepMove('prev');
	const stepNext = () => stepMove('next');
	// `oninput` on the scrubber fires on every drag pixel — collapse a burst
	// into one sync 80 ms after the user comes to rest. stepIdx still
	// updates on every input so the visual scrubber position tracks live.
	const _syncScrubbed = debounce(syncAllToStep, 80);
	function scrub(i: number) {
		stopPlay();
		stepIdx = i;
		// A frame that is here already follows the pointer.
		if (readySteps[i]) void syncAllToStep();
		else _syncScrubbed();
	}

	/**
	 * The time the radars and NEXRAD are asked for at one step.
	 *
	 * @param i The step.
	 * @returns Its time, or null for the newest step, which gets whatever is
	 *     newest.
	 */
	function frameTimeAt(i: number): string | null {
		return i < 0 || i >= steps.length - 1 ? null : steps[i].ts;
	}

	function refreshNexrad() {
		if (!map || !styleReady) return;
		if (map.getLayer('nexrad-layer')) map.removeLayer('nexrad-layer');
		if (map.getSource('nexrad')) map.removeSource('nexrad');
		_appliedNexrad = null;
		if (!nexradEnabled) {
			frameStore().release(slotOf('nexrad'));
			return;
		}
		const ref = nexradRefAt(stepIdx);
		frameStore().show(slotOf('nexrad'), ref.key);
		_appliedNexrad = ref.key;
		map.addSource('nexrad', {
			type: 'image', url: sourceUrl(ref), coordinates: extentCorners(nexradExtent)
		});
		map.addLayer(
			{
				id: 'nexrad-layer',
				type: 'raster',
				source: 'nexrad',
				paint: { 'raster-opacity': layerOpacity.nexrad, 'raster-fade-duration': 0 }
			},
			'range-fill'
		);
	}

	/** The NEXRAD frame the map's source was given last. */
	let _appliedNexrad: string | null = null;
	let nexradFetchToken = 0;

	/** The NEXRAD mosaic at one step. Its address gives the time, so it is its own key. */
	function nexradRefAt(i: number): FrameRef {
		const url = nexradUrlFor(frameTimeAt(i));
		return { key: url, url };
	}

	/**
	 * Load the NEXRAD mosaic for the current step.
	 *
	 * @returns Its swap, or null when it is off or already on screen.
	 * @throws When the frame cannot be loaded.
	 */
	async function prepareNexrad(): Promise<FrameApply | null> {
		if (!map || !nexradEnabled || !map.getSource('nexrad')) return null;
		const ref = nexradRefAt(stepIdx);
		const token = ++nexradFetchToken;
		if (ref.key === _appliedNexrad) {
			frameStore().stay(slotOf('nexrad'));
			return null;
		}
		const coordinates = extentCorners(nexradExtent);
		await frameStore().request(slotOf('nexrad'), ref);
		if (token !== nexradFetchToken) return null;
		return () => {
			const src = map?.getSource('nexrad') as maplibregl.ImageSource | undefined;
			if (!src) return;
			src.updateImage({ url: sourceUrl(ref), coordinates });
			frameStore().show(slotOf('nexrad'), ref.key);
			_appliedNexrad = ref.key;
		};
	}

	const radarLayerId = (id: string) => `radar-${id}-layer`;
	const radarSrcId = (id: string) => `radar-${id}-src`;

	/**
	 * One radar's scan at one step.
	 *
	 * The address carries the radar, the moment and the time, so it is its
	 * own key. While a newer scan can still change the answer it carries the
	 * page's cache-buster as well, which `pokeOverlays` moves on.
	 */
	function radarRefAt(id: string, i: number): FrameRef {
		const time = frameTimeAt(i);
		const ms = time === null ? null : parseStepTs(time);
		const key = scanImagePath({
			radar: id, moment: currentMoment, time,
			buster: scanBuster(ms, Date.now(), _forceBuster)
		});
		return { key, url: apiUrl(key) };
	}

	/** Every frame the layers that are on will show at one step. */
	function frameRefsAt(i: number): FrameRef[] {
		if (tiltEngaged) {
			const tilt = tiltRefAt(i);
			return tilt ? [tilt] : [];
		}
		const comp = compositeRefAt(i);
		return [
			...(comp ? [comp] : []),
			...(nexradEnabled ? [nexradRefAt(i)] : []),
			...drawnRadars.map((id) => radarRefAt(id, i))
		];
	}

	/** The frames of each step, as last planned. */
	let plannedSteps: FrameRef[][] = [];

	/** Tell the frame store what this pane will want, nearest step first. */
	function planFrames(): void {
		plannedSteps = steps.map((_, i) => frameRefsAt(i));
		const order = loadOrder(stepIdx, steps.length, playing);
		frameStore().plan(slotOf('plan'),
			(playing || hasMount ? order : order.slice(0, NEAR_FRAMES))
				.flatMap((i) => plannedSteps[i]));
		markReady();
	}

	/** Note which steps can be shown without waiting for the network. */
	function markReady(): void {
		const store = frameStore();
		const next = plannedSteps.map((refs) => store.covers(refs, stepsFor !== ''));
		loadPace.note(next.filter(Boolean).length, performance.now());
		const now = untrack(() => readySteps);
		if (next.length !== now.length || next.some((r, i) => r !== now[i])) readySteps = next;
	}

	$effect(() => {
		void steps; void stepIdx; void playing; void composite; void stepsFor; void frameUnit;
		void drawnRadars; void currentMoment; void nexradEnabled; void tiltEngaged; void tiltEl;
		void hasMount;
		untrack(planFrames);
	});

	// Track which radar overlays we've added so refresh doesn't have to walk
	// the entire MapLibre style. Previously this called `map.getStyle().layers`
	// which deep-copies the basemap style on every invocation — very expensive
	// when opacity-slider drags fire ~60 of these per second.
	const _addedOverlays = new Set<string>();
	// The key of the frame applied last per radar. See prepareRadars.
	const _appliedRadarUrl = new Map<string, string>();

	// The single X-band radar eligible for tilt mode right now, or null.
	// Conditions: exactly one radar active, it's an X-band with a known
	// elevation list, and the current moment exists in radar-display.
	function singleTiltRadar(): RadarMeta | null {
		if (activeRadars.length !== 1) return null;
		const r = radars.find((x) => x.id === activeRadars[0]);
		if (!r || r.kind !== 'xband' || !r.elevations || !r.elevations.length) return null;
		return r;
	}
	// The radar whose radarca overlay should be suppressed because the tilt
	// overlay is rendering it instead.
	function tiltOverlayRadarId(): string | null {
		if (tiltEl < 1) return null;
		const r = singleTiltRadar();
		if (!r) return null;
		if (!tiltSourceFor(currentMoment)) return null;  // moment has no tilt source
		return r.id;
	}

	function refreshRadarOverlays() {
		if (!map || !styleReady) return;
		const active = new Set(drawnRadars);
		// When tilt mode owns a radar, drop it from the radarca overlay set
		// so the two don't stack — the tilt overlay handles it instead. The
		// removal branch below then tears down any radarca overlay we'd
		// previously added for it.
		const suppressed = tiltOverlayRadarId();
		if (suppressed) active.delete(suppressed);

		// remove overlays no longer active
		for (const id of [..._addedOverlays]) {
			if (active.has(id)) continue;
			if (map.getLayer(radarLayerId(id))) map.removeLayer(radarLayerId(id));
			if (map.getSource(radarSrcId(id))) map.removeSource(radarSrcId(id));
			_addedOverlays.delete(id);
			bumpOverlayOrder();
			_appliedRadarUrl.delete(id);
			frameStore().release(slotOf(`radar:${id}`));
		}
		// add overlays newly active
		for (const id of active) {
			if (_addedOverlays.has(id)) continue;
			const r = radars.find((x) => x.id === id);
			if (!r) continue;
			const e = frameExtent(r);
			// Record the frame the source is created with, so the first
			// syncRadarOverlayTime after an add doesn't put it on again.
			const ref = radarRefAt(id, stepIdx);
			_appliedRadarUrl.set(id, ref.key);
			map.addSource(radarSrcId(id), {
				type: 'image', url: sourceUrl(ref), coordinates: extentCorners(e)
			});
			const layer: maplibregl.AddLayerObject = {
				id: radarLayerId(id),
				type: 'raster',
				source: radarSrcId(id),
				paint: { 'raster-opacity': overlayOpacity, 'raster-fade-duration': 0 }
			};
			// A NEXRAD frame covers 400 km and would hide every X-band scan
			// under it, so it goes beneath the lowest one on the map. Each
			// X-band layer is added just under the markers, so the earliest
			// still in the set is the lowest. An X-band added later lands
			// above every NEXRAD for the same reason.
			const lowestOwn = isNexrad(id)
				? [..._addedOverlays].find((x) => !isNexrad(x))
				: undefined;
			if (lowestOwn && map.getLayer(radarLayerId(lowestOwn))) {
				map.addLayer(layer, radarLayerId(lowestOwn));
			} else {
				addOverlayBelowMarkers(map, layer);
			}
			_addedOverlays.add(id);
			bumpOverlayOrder();
			// Feed the readout too. The source loads its frame by itself
			// here, and prepareRadars then skips it as already applied.
			void fillReadoutFrame(id, ref, e);
		}
		syncBaseSources();
	}

	// Tilt overlay (Phase 2: scrubbable). When a single X-band radar is
	// active and an elevation is picked, the time strip is driven by the
	// radar-display frame list (built in loadComposite); this fn renders
	// the frame at the current stepIdx. Tears down the overlay when tilt
	// isn't engaged. _tiltGeo (center + range) is captured in
	// loadComposite so a scrub/play tick doesn't re-fetch metadata.
	let _tiltToken = 0;
	let _tiltGeo: { lon: number; lat: number; range_km: number } | null = null;
	/** What the tilt overlay is currently showing, for the beam surface. */
	let _tiltShown = $state<{
		key: string; extent: Extent; lng: number; lat: number;
	} | null>(null);

	/**
	 * The tilt frame at one step.
	 *
	 * Tilt steps keep radar-display's own frame number in `imageName`, 0
	 * being the newest.
	 *
	 * @param i The step.
	 * @returns The frame, or null when tilt is off or there is no such step.
	 */
	function tiltRefAt(i: number): FrameRef | null {
		const radar = tiltOverlayRadarId();
		const moment = tiltSourceFor(currentMoment);
		const s = steps[i];
		if (!radar || !moment || !_tiltGeo || !s || stepsFor !== '') return null;
		const frame = Number.parseInt(s.imageName, 10);
		if (!Number.isFinite(frame)) return null;
		const key = tiltImagePath({ radar, elevation: tiltEl, moment, frame, time: s.ts });
		return { key, url: apiUrl(key) };
	}
	// Build a Step for a tilt frame, parsing the radar_plot timestamp for
	// the scrubber labels. ts is radar-local ("Tue, 19 May 2026 20:16:03").
	function tiltStep(frame: number, ts: string | null, i: number): Step {
		const d = ts ? new Date(ts) : null;
		const ok = d && !Number.isNaN(d.getTime());
		return {
			i,
			ts: ok ? d!.toISOString() : null,
			imageName: String(frame),
			day: ok ? d!.toUTCString().slice(0, 3).toUpperCase() : '',
			date: ok ? d!.toISOString().slice(0, 10) : '',
			time: ok ? d!.toISOString().slice(11, 19) : ''
		};
	}
	/**
	 * Show the tilt frame of the current step, or take the tilt off the map.
	 *
	 * @returns Whether the step's frame is on screen.
	 */
	async function refreshTilt(): Promise<boolean> {
		if (!map || !styleReady) return false;
		const id = tiltOverlayRadarId();
		const tiltMoment = tiltSourceFor(currentMoment);
		// Not engaged → tear down and bail.
		if (!id || !tiltMoment || !_tiltGeo) {
			// Bumped only when a layer really goes, since this runs on every
			// refresh while tilt is off.
			if (map.getLayer('tilt-overlay-layer')) {
				map.removeLayer('tilt-overlay-layer');
				bumpOverlayOrder();
			}
			if (map.getSource('tilt-overlay')) map.removeSource('tilt-overlay');
			// Assigned without reading it first: this runs inside effects,
			// and a read here would make the effect depend on what it writes.
			tiltSampler.clear();
			tiltFrame = null;
			frameStore().release(slotOf('tilt'));
			return false;
		}
		const myToken = ++_tiltToken;
		const isCurrent = () => myToken === _tiltToken && !!map && styleReady;
		const ref = tiltRefAt(stepIdx);
		if (!ref) return false;
		const painting = steps[stepIdx]?.ts ?? null;
		const { lon, lat, range_km: km } = _tiltGeo;
		// The scan's own center and range, as /api/upstream/tilt_steps
		// reports them, so the box follows the elevation rather than the
		// radar's nominal range.
		const { dLat, dLon } = rangeSpanDeg(lat, km * 1000);
		const shownExtent: Extent = { west: lon - dLon, east: lon + dLon,
			south: lat - dLat, north: lat + dLat };
		const coords = extentCorners(shownExtent);
		let frame: LoadedFrame<ImageBitmap>;
		try {
			frame = await frameStore().request(slotOf('tilt'), ref);
		} catch (e) {
			if (isCurrent()) {
				frameErrors = { tilt: e instanceof Error ? e.message : String(e) };
				if (!playing) pictureMissing = true;
			}
			return false;
		}
		if (!isCurrent()) return false;
		const url = sourceUrl(ref);
		frameStore().show(slotOf('tilt'), ref.key);
		paintedTs = painting;
		pictureMissing = false;
		// Held so the beam surface can draw this same frame at its own
		// heights when the mesh is on. The angle is the radar's, not
		// the folder index the URL carries.
		_tiltShown = { key: ref.key, extent: shownExtent, lng: lon, lat };
		// And for the readout.
		tiltFrame = tiltSampler.hold(sampled(frame))
			? { extent: shownExtent, radar: id, moment: tiltMoment }
			: null;
		const src = map.getSource('tilt-overlay') as maplibregl.ImageSource | undefined;
		if (src && typeof src.updateImage === 'function') {
			src.updateImage({ url, coordinates: coords });
		} else {
			if (map.getLayer('tilt-overlay-layer')) map.removeLayer('tilt-overlay-layer');
			if (map.getSource('tilt-overlay')) map.removeSource('tilt-overlay');
			map.addSource('tilt-overlay', { type: 'image', url, coordinates: coords });
			addOverlayBelowMarkers(map, {
				id: 'tilt-overlay-layer',
				type: 'raster',
				source: 'tilt-overlay',
				paint: { 'raster-opacity': overlayOpacity, 'raster-fade-duration': 0 }
			});
			bumpOverlayOrder();
		}
		return true;
	}

	// Opacity changes are a hot path (slider drag) — keep them off the heavy
	// add/remove path. setPaintProperty is O(1) per layer.
	function applyOpacity() {
		if (!map || !styleReady) return;
		for (const id of _addedOverlays) {
			if (map.getLayer(radarLayerId(id))) {
				map.setPaintProperty(radarLayerId(id), 'raster-opacity', overlayOpacity);
			}
		}
		// The tilt overlay is one radar's own imagery, so it moves with them.
		if (map.getLayer('tilt-overlay-layer')) {
			map.setPaintProperty('tilt-overlay-layer', 'raster-opacity', overlayOpacity);
		}
		if (map.getLayer('comp-overlay-layer')) {
			map.setPaintProperty('comp-overlay-layer', 'raster-opacity',
				layerOpacity.composite);
		}
		if (map.getLayer('nexrad-layer')) {
			map.setPaintProperty('nexrad-layer', 'raster-opacity',
				layerOpacity.nexrad);
		}
	}

	/**
	 * Load one radar's frame into the readout sampler.
	 *
	 * Silent on failure: a readout that cannot sample reports nothing, which
	 * is the same answer it gives over empty sky.
	 *
	 * @param id The radar.
	 * @param ref The frame the overlay was given.
	 * @param e The box it was placed in.
	 */
	async function fillReadoutFrame(
		id: string,
		ref: FrameRef,
		e: Extent
	): Promise<void> {
		const isCurrent = () => _appliedRadarUrl.get(id) === ref.key;
		try {
			const frame = await frameStore().request(slotOf(`radar:${id}`), ref);
			if (!isCurrent()) return;
			frameStore().show(slotOf(`radar:${id}`), ref.key);
			holdRadarFrame(id, frame, e);
		} catch {
			// Not on screen after all, so the next step may try it again.
			if (isCurrent()) _appliedRadarUrl.delete(id);
		}
	}

	/**
	 * Keep one radar's decoded frame for the cursor readout.
	 *
	 * Called from both paths that put a frame on screen, the first add and
	 * every later update. Feeding it only on the add left the held pixels
	 * at whatever the radar was showing when it came on, so after a scrub
	 * the cursor reported a value the picture no longer had.
	 *
	 * @param id The radar.
	 * @param frame The frame, already decoded.
	 * @param e The box it was placed in.
	 */
	function holdRadarFrame(id: string, frame: LoadedFrame<ImageBitmap>, e: Extent): void {
		const img = sampled(frame);
		// The per-radar frame, which answers wherever the cursor is.
		let held = radarSamplers.get(id);
		if (!held) {
			held = { sampler: new FrameSampler(bumpRadarFrames), extent: e };
			radarSamplers.set(id, held);
		}
		held.extent = e;
		if (!held.sampler.hold(img)) radarSamplers.delete(id);
		bumpRadarFrames();
		// And the single-radar frame, which `data-readout-frame` and the
		// export caption both report.
		if (activeRadars.length === 1 && activeRadars[0] === id) {
			readoutFrame = sampler.hold(img) ? { extent: e, radar: id } : null;
		}
	}

	/**
	 * How long a change settles before the address bar is rewritten.
	 *
	 * Long enough that dragging the map writes once at the end rather than
	 * on every frame of the drag, and short enough that a link copied
	 * straight after a click is the view on screen. A drag emits a move
	 * event per rendered frame, so an unthrottled write would call
	 * replaceState around 60 times a second.
	 */
	const LINK_DEBOUNCE_MS = 400;

	/** What a link may name on this deployment, for validating one. */
	function linkVocabulary() {
		const units: Record<string, string[]> = {};
		for (const [pid, entry] of Object.entries(productUnits ?? {})) {
			units[pid] = [...entry.units];
		}
		return {
			products: Object.keys(compExtent ?? COMP_EXTENT),
			radars: radars.map((r) => r.id),
			moments: MOMENTS.map((m) => m.key),
			// The console's toggles, gated by what this profile supplies,
			// rather than ALL_OVERLAYS, which names only the four data
			// overlays and spells them with underscores.
			overlays: linkOverlayNames(overlays),
			units
		};
	}

	/** Which overlay toggles are on, as a link names them. */
	function overlayNames(): string[] {
		const on: string[] = [];
		if (watershedsOn) on.push('watersheds');
		if (riversOn) on.push('rivers');
		if (reservoirsOn) on.push('reservoirs');
		if (terrainOn) on.push('terrain');
		if (streamGaugesOn) on.push('stream-gauges');
		if (burnScarsOn) on.push('burn-scars');
		if (camerasOn) on.push('cameras');
		if (nexradEnabled) on.push('nexrad');
		return on;
	}

	/**
	 * Turn a link's overlay list into the toggles.
	 *
	 * Every toggle is set, including the ones the link leaves out, because
	 * a link describes a whole view. Setting only what it names would leave
	 * the reader's own overlays on top of the sender's.
	 *
	 * @param names What the link listed.
	 */
	function applyOverlayNames(names: readonly string[]): void {
		const has = (n: string) => names.includes(n);
		watershedsOn = has('watersheds');
		riversOn = has('rivers');
		reservoirsOn = has('reservoirs');
		// Older links named the relief and the 3D mesh separately.
		terrainOn = has('terrain') || has('terrain-3d');
		streamGaugesOn = has('stream-gauges');
		burnScarsOn = has('burn-scars');
		camerasOn = has('cameras');
		nexradEnabled = has('nexrad');
	}

	/** Read the current URL and apply whatever this deployment recognizes. */
	function applyLink(): void {
		// Only the primary pane reads the link. A second pane reading the
		// same one would come up identical to the first, which is the one
		// view a comparison cannot show anything in.
		if (typeof window === 'undefined' || !isPrimary) return;
		const link = decodeLink(window.location.search, linkVocabulary());
		if (!hasAny(link)) return;
		if (link.product) composite = link.product as Composite;
		if (link.moment) currentMoment = link.moment;
		if (link.radars.length > 0) activeRadars = [...link.radars];
		// A link that names a NEXRAD site shows the sites, or its imagery
		// would draw with no pin and no row to say whose it is.
		if (activeRadars.some(isNexrad)) nexradSitesOn = true;
		// The unit is resolved against the product the link just set, not
		// against whatever was selected a moment ago.
		currentUnit = resolveUnit(
			unitChoices(productUnits, composite), link.unit);
		// An overlay list is applied whole, even an empty one, since the
		// link said which overlays the view had.
		const raw = new URLSearchParams(window.location.search);
		if (raw.has('o')) applyOverlayNames(link.overlays);
		// On mount this runs before the map is constructed, so the camera
		// is held for the constructor instead of being dropped. It used to
		// be dropped: a link opened in a fresh browser restored the
		// product, the radars and the overlays, and then showed them at
		// the default view, which is the one thing a link is for. Found on
		// 2026-11-21 by a harness that pinned the camera through a link
		// and got the default bearing back.
		pendingLinkCamera = link.camera ?? null;
		if (pendingLinkCamera && map) {
			map.jumpTo({
				center: [pendingLinkCamera.lon, pendingLinkCamera.lat],
				zoom: pendingLinkCamera.zoom,
				bearing: pendingLinkCamera.bearing,
				pitch: pendingLinkCamera.pitch
			});
			pendingLinkCamera = null;
		}
		_linkTs = link.ts;
	}

	// The frame a link asked for, held until the step list arrives. The
	// position travels as a time, so it is matched against the steps rather
	// than used as an index: indices shift as the window rolls, and an hour
	// later the 30th step is a different minute.
	let _linkTs: string | null = null;
	/**
	 * A camera a link asked for before the map existed.
	 *
	 * `applyLink` runs during mount, ahead of the constructor, because the
	 * product and radar ids it sets have to be corrected against what this
	 * deployment publishes before the map is built. So the camera waits
	 * here and the constructor takes it.
	 */
	let pendingLinkCamera: LinkCamera | null = null;

	/** The camera, for a link. Null before the map exists. */
	function linkCamera(): LinkCamera | null {
		if (!map) return null;
		const c = map.getCenter();
		return {
			lon: c.lng, lat: c.lat, zoom: map.getZoom(),
			bearing: map.getBearing(), pitch: map.getPitch()
		};
	}

	let _lastLink = '';

	// ---- pane locking ------------------------------------------------------
	//
	// The primary pane publishes the time and the camera; the other follows.
	// Both guards exist because following writes the same state that
	// publishing reads, and without them each pane would answer the other
	// forever.
	let _applyingShared = false;
	// Whether this pane shares its camera and cursor right now. Time is
	// shared on `compare` alone, since one strip drives every pane.
	const locked = $derived(compare && linked);
	// This pane's camera once a move settles, published for the harness.
	// Set from moveend rather than from every frame of a drag, so it
	// changes once per gesture instead of sixty times a second.
	let settledCamera = $state<LinkCamera | null>(null);
	// Tracked on every rotate rather than at moveend, because the needle
	// has to follow the drag that turns the map.
	let mapBearing = $state(0);

	/** Face north, from the compass. */
	function faceNorth(): void {
		if (!map) return;
		const want = resetCamera(map.getBearing(), map.getPitch());
		if (want) map.easeTo({ ...want, duration: 300 });
	}

	/** Publish this pane's frame time, so the other pane can match it. */
	function publishTime(): void {
		if (!isPrimary || _applyingShared) return;
		const ts = steps[stepIdx]?.ts ?? null;
		if (ts !== sharedTime) sharedTime = ts;
	}

	/**
	 * Move to the step nearest the shared time.
	 *
	 * By time rather than by index, because the panes can be on products
	 * with different cadences and index 12 is then a different minute in
	 * each. Nothing happens when no step is within the window, which leaves
	 * the pane where it is rather than jumping it somewhere unrelated.
	 */
	function followTime(): void {
		if (isPrimary || !sharedTime || steps.length === 0) return;
		const at = stepForTime(steps, sharedTime, STEP_TOLERANCE_MS);
		if (at !== null && at !== stepIdx) {
			_applyingShared = true;
			stepIdx = at;
			_applyingShared = false;
			// And load the frame. Moving the index alone moved this pane's
			// scrubber and left its imagery on whatever it had last
			// fetched, so the panes read as locked and were not. Nothing
			// else drives a load here: the primary pane calls this itself
			// from stepMove, and a follower has no such call.
			void syncAllToStep();
		}
	}

	// Where to draw this pane's crosshair, in its own screen pixels, and
	// what it reads there. A pane the pointer is in draws nothing extra,
	// since the pointer is already the mark.
	let followAt = $state<{ x: number; y: number } | null>(null);
	let followValue = $state<string | null>(null);
	/** Whether the pointer is in this pane's map. */
	let hovering = $state(false);
	// Where the pointer is in this pane, so the pane under it draws the
	// same crosshair the others are drawing. Three panes marking one
	// place with two different shapes makes the reader check which mark
	// is theirs before reading the numbers.
	let pointerAt = $state<{ x: number; y: number } | null>(null);

	/**
	 * Follow the pointer across this pane, drag or no drag.
	 *
	 * @param e The DOM event.
	 */
	function onPointerMove(e: PointerEvent): void {
		const box = mapDiv?.getBoundingClientRect();
		if (!box) return;
		pointerAt = { x: e.clientX - box.left, y: e.clientY - box.top };
		hovering = true;
		// A drag moves the world under the pointer, so the ground the
		// other panes should mark changes with no MapLibre mousemove to
		// report it. Read it from the map directly.
		const at = map?.unproject([pointerAt.x, pointerAt.y]);
		if (at) sharedCursor = { lng: at.lng, lat: at.lat };
	}

	/** The pointer left this pane. */
	function onPointerGone(): void {
		pointerAt = null;
		hovering = false;
		sharedCursor = null;
		readoutValue = null;
		readoutAt = null;
	}

	/**
	 * Mark the shared ground point on this pane and read its value.
	 *
	 * Runs on every pane but the one the pointer is in, so a reader
	 * hovering one map sees the same place called out on the others with
	 * each product's own number beside it.
	 */
	function followCursor(): void {
		if (!map || !locked || !sharedCursor || hovering) {
			followAt = null;
			followValue = null;
			return;
		}
		const at = map.project([sharedCursor.lng, sharedCursor.lat]);
		const size = mapSize();
		if (at.x < 0 || at.y < 0 || at.x > size.width || at.y > size.height) {
			followAt = null;
			followValue = null;
			return;
		}
		followAt = { x: at.x, y: at.y };
		followValue = valueAt(sharedCursor);
	}

	$effect(() => {
		void sharedCursor; void locked; void hovering; void paintedTs;
		followCursor();
	});

	// Where each pin lands in this pane, and what this pane's imagery
	// says there. One entry per pin that is on screen; a pin panned out
	// of view is still a pin, it just has nothing to draw.
	let pinMarks = $state<
		{ id: string; label: string; x: number; y: number; value: string | null }[]
	>([]);

	/**
	 * Place every pin in this pane and read its value.
	 *
	 * Re-run on each frame as well as on each camera move, because the
	 * point of a pin is to hold still while the imagery under it
	 * changes.
	 */
	function placePins(): void {
		if (!map || sharedPins.length === 0) {
			pinMarks = [];
			return;
		}
		const size = mapSize();
		const out: typeof pinMarks = [];
		for (const [i, pin] of sharedPins.entries()) {
			const at = map.project([pin.lng, pin.lat]);
			if (at.x < 0 || at.y < 0 || at.x > size.width || at.y > size.height) {
				continue;
			}
			out.push({
				id: pin.id,
				label: pinLabel(i),
				x: at.x,
				y: at.y,
				value: valueAt(pin)
			});
		}
		pinMarks = out;
	}

	$effect(() => {
		void sharedPins; void paintedTs; void composite; void currentMoment;
		placePins();
	});

	// How far this pane's step sits from the shared time, for the label.
	// Read from the step list rather than from the painted frame, so it
	// states what this product can supply instead of flickering on for the
	// length of every load.
	const frameOffset = $derived(
		compare ? frameOffsetLabel(steps[stepIdx]?.ts ?? null, sharedTime) : null
	);

	/** Publish this pane's camera, so the other pane can match it. */
	function publishCamera(): void {
		if (!locked || _applyingShared || !map) return;
		const c = linkCamera();
		if (!c) return;
		const same = sharedCamera
			&& Math.abs(sharedCamera.lon - c.lon) < 1e-9
			&& Math.abs(sharedCamera.lat - c.lat) < 1e-9
			&& Math.abs(sharedCamera.zoom - c.zoom) < 1e-9
			&& Math.abs(sharedCamera.bearing - c.bearing) < 1e-9
			&& Math.abs(sharedCamera.pitch - c.pitch) < 1e-9;
		if (!same) sharedCamera = c;
	}

	/**
	 * Match the other pane's camera.
	 *
	 * `jumpTo` rather than an animation: two panes easing at slightly
	 * different times read as lag, and the comparison is between the
	 * pictures rather than the motion.
	 */
	function followCamera(): void {
		if (!locked || !map || !sharedCamera) return;
		const c = linkCamera();
		if (!c) return;
		const d = sharedCamera;
		if (Math.abs(d.lon - c.lon) < 1e-7 && Math.abs(d.lat - c.lat) < 1e-7
			&& Math.abs(d.zoom - c.zoom) < 1e-4
			&& Math.abs(d.bearing - c.bearing) < 1e-4
			&& Math.abs(d.pitch - c.pitch) < 1e-4) return;
		_applyingShared = true;
		map.jumpTo({
			center: [d.lon, d.lat], zoom: d.zoom,
			bearing: d.bearing, pitch: d.pitch
		});
		_applyingShared = false;
	}

	$effect(() => {
		void stepIdx; void steps;
		publishTime();
	});
	/** Whether the strip says that the picture is still on its way. */
	let loadingShown = $state(false);
	/** A wait shorter than this needs no notice, and a flicker of one is worse. */
	const LOADING_NOTICE_MS = 300;
	$effect(() => {
		loadingShown = false;
		// The step list still describes the last product, whose picture is up.
		const listDue = composite !== 'none' && !tiltEngaged && stepsFor !== composite;
		if (!listDue
			&& (steps.length === 0 || paintedTs === (steps[stepIdx]?.ts ?? null))) return;
		const timer = setTimeout(() => { loadingShown = true; }, LOADING_NOTICE_MS);
		return () => { clearTimeout(timer); };
	});
	/** How often a picture that is missing at rest is asked for again. */
	const MISSING_RETRY_MS = 10_000;
	$effect(() => {
		if (!pictureMissing || playing) return;
		const timer = setInterval(() => {
			if (!document.hidden) void syncAllToStep();
		}, MISSING_RETRY_MS);
		return () => { clearInterval(timer); };
	});
	/** What the strip says about the picture. A loop that keeps failing isn't loading. */
	const pictureNote = $derived.by(() => {
		if (pictureMissing && (playing || !loadingShown)) return 'no picture';
		return loadingShown ? 'loading' : null;
	});
	// The page draws the strip, below both panes, so neither pane loses
	// height to it. Only the primary pane publishes one.
	$effect(() => {
		timeStrip = isPrimary
			? {
				stepIdx: stripIdx, totalSteps: steps.length, stepLabel, playing,
				ready: readySteps,
				note: pictureNote,
				activity, times: steps.map((s) => s.ts ?? null),
				speed: playSpeed,
				onFirst: stepFirst, onPrev: stepPrev,
				onTogglePlay: togglePlay, onNext: stepNext,
				onLast: stepLast, onScrub: scrub,
				onSpeed: (s: number) => { playSpeed = normalizeSpeed(s); }
			}
			: null;
	});
	$effect(() => {
		void sharedTime; void steps;
		followTime();
	});
	$effect(() => {
		void sharedCamera; void locked;
		followCamera();
	});

	/**
	 * Write the view into the address bar.
	 *
	 * `replaceState` rather than `pushState`, so scrubbing a 31-step loop
	 * does not leave 31 entries in the back button. Skipped when the string
	 * would not change, which it does not during a play loop that stays on
	 * one frame.
	 */
	function writeLink(): void {
		if (typeof window === 'undefined' || !prefsReady || !isPrimary) return;
		const q = encodeLink({
			product: composite === 'none' ? null : composite,
			ts: steps[stepIdx]?.ts ?? null,
			radars: [...activeRadars],
			moment: currentMoment,
			unit: currentUnit,
			overlays: overlayNames(),
			camera: linkCamera()
		});
		if (q === _lastLink) return;
		_lastLink = q;
		// Merged, not replaced. `?diag=probe` turns on the structural
		// probe the visual baseline reads, and rebuilding the query from
		// the link alone drops it the moment the first view settles.
		const merged = mergeQuery(window.location.search, q);
		history.replaceState(null, '',
			merged ? `${window.location.pathname}?${merged}`
				: window.location.pathname);
	}

	const writeLinkSoon = debounce(writeLink, LINK_DEBOUNCE_MS);

	let _radarSyncToken = 0;

	/**
	 * Load every active radar's frame, concurrently, and return their swaps.
	 *
	 * The loads run together rather than one after another. Awaiting each
	 * radar in turn left the decode semaphore (4 slots) holding one image at
	 * a time, so six radars cost six serial round trips and the play loop
	 * paid for it with a 180 ms per-radar interval penalty.
	 *
	 * @returns One apply per radar whose frame changed and loaded.
	 */
	async function prepareRadars(): Promise<FrameApply[]> {
		if (!map || !styleReady) return [];
		const myToken = ++_radarSyncToken;
		const isCurrent = () => myToken === _radarSyncToken && !!map && styleReady;
		// Snapshot the targets so a later mutation to activeRadars doesn't
		// race the loop.
		const targets = drawnRadars
			.map((id) => {
				const r = radars.find((x) => x.id === id);
				if (!r) return null;
				return { id, ref: radarRefAt(id, stepIdx), e: frameExtent(r) };
			})
			.filter((t) => t !== null);

		const prepared = await Promise.all(targets.map(async (t) => {
			// Skip frames already on screen and held for the readout. This
			// runs on each step change plus the 120s poke, and the key
			// carries the time and the cache-buster, so a genuine refresh
			// still gets through.
			if (_appliedRadarUrl.get(t.id) === t.ref.key && radarSamplers.has(t.id)) {
				frameStore().stay(slotOf(`radar:${t.id}`));
				return null;
			}
			try {
				const frame = await frameStore().request(slotOf(`radar:${t.id}`), t.ref);
				return isCurrent() ? { ...t, frame } : null;
			} catch {
				// A radar with no scan for this time keeps its last one.
				return null;
			}
		}));

		const applies: FrameApply[] = [];
		for (const t of prepared) {
			if (!t || !isCurrent()) continue;
			const src = map.getSource(radarSrcId(t.id)) as maplibregl.ImageSource | undefined;
			if (!src) continue;
			applies.push(() => {
				src.updateImage({ url: sourceUrl(t.ref), coordinates: extentCorners(t.e) });
				frameStore().show(slotOf(`radar:${t.id}`), t.ref.key);
				_appliedRadarUrl.set(t.id, t.ref.key);
				holdRadarFrame(t.id, t.frame, t.e);
			});
		}
		return applies;
	}

	/** Load and apply the radar overlays on their own, outside a barrier. */
	async function syncRadarOverlayTime(): Promise<void> {
		for (const apply of await prepareRadars()) apply();
	}

	// ---- reactive sync ------------------------------------------------------
	// Mutator helpers (setSelection / toggleRadar / etc.) directly call the
	// corresponding refresh fn. The $effects below cover state changes that
	// don't go through those helpers — composite mode, moment, opacity,
	// NEXRAD toggle, theme. We intentionally don't track `activeRadars` here
	// to avoid double-firing on every click.
	$effect(() => {
		void radarStatus;
		syncBaseSources();
	});
	// The address bar follows the view. Debounced, so a drag writes once.
	$effect(() => {
		void composite; void currentUnit; void currentMoment;
		void activeRadars; void stepIdx; void steps;
		void watershedsOn; void riversOn; void reservoirsOn; void terrainOn;
		void streamGaugesOn; void burnScarsOn; void camerasOn;
		void nexradEnabled;
		if (!prefsReady) return;
		writeLinkSoon();
	});

	$effect(() => {
		void composite;
		void frameUnit;                 // a published unit has its own manifest
		void activeRadars.length;       // crossing 0↔N flips manifest source
		void currentMoment;
		void nexradEnabled;             // toggling NEXRAD when nothing else is on
		void tiltEl;                    // entering/leaving tilt rebuilds the step list
		// Nothing is loaded until onMount has validated the restored state
		// against what this deployment publishes. `composite` holds the
		// module default until then, and that default is AQPI's `comp_ref`,
		// so an ungated first run asked XQPI for a product it does not have
		// and took a 404 on every page load. prefsReady flips inside the
		// map's own load handler, which is after the site payload and after
		// the correction, so the first real run still happens there.
		void prefsReady;
		if (!prefsReady) return;
		untrack(() => { loadComposite(); });
	});
	// Untracked, because refreshNexrad tears the source down and rebuilds
	// it, and it reads the opacity and the frame time on the way. Tracked,
	// those reads re-ran this on every opacity input and every playback
	// step. Opacity has applyOpacity and time has syncAllToStep.
	$effect(() => {
		void nexradEnabled;
		untrack(refreshNexrad);
	});
	// Opacity slider — cheap setPaintProperty per layer, no source churn.
	$effect(() => {
		void layerOpacity;
		applyOpacity();
	});
	$effect(() => {
		void measurePoints; void styleReady;
		syncMeasureLayer();
	});
	// Moment switch — swaps every active overlay to the new moment.
	$effect(() => {
		void currentMoment;
		syncRadarOverlayTime();
	});
	// Tilt mode — re-evaluate radarca-overlay suppression when the
	// elevation pick / active-radar set / moment changes. The frame render
	// itself is driven by loadComposite → syncAllToStep (which owns the
	// step list), so we don't call refreshTilt here.
	$effect(() => {
		void tiltEl;
		void currentMoment;
		void activeRadars.length;
		refreshRadarOverlays();
	});
	// Watershed + reservoir toggles. Persist immediately so a reload
	// restores the user's choice, and re-run the geography refresh so the
	// layer appears / disappears without a full re-mount.
	$effect(() => {
		void watershedsOn;
		void riversOn;
		void reservoirsOn;
		void terrainOn;
		void streamGaugesOn;
		void burnScarsOn;
		void camerasOn;
		void applyOverlays(theme.resolved);
	});
	// The terrain's 3D mesh, which shares its source with the hillshade.
	$effect(() => {
		void terrainOn;
		refreshTerrain3D();
	});
	// The age slider only pushes a new filter, so dragging it does not
	// refetch or re-add anything.
	$effect(() => {
		void burnScarYears;
		applyBurnScarFilter();
	});

	// ---- bulk-action helpers ------------------------------------------------
	// Fit the viewport to encompass every currently-active radar's range circle
	// (lon/lat ± range_m). Skips the no-op cases (empty selection, single radar
	// already fully on-screen) since they'd just yank the camera around.
	// User spec 2026-05-18: presets should auto-frame the radars they select
	// so the operator doesn't have to scroll to find them.
	function fitToActiveRadars(opts: { animate?: boolean } = {}) {
		if (!map || !styleReady) return;
		const b = selectionBounds(radars, activeRadars);
		// Null means nothing is selected, and the camera is left where the
		// reader put it. $lib/map/selection holds the fold, because an empty
		// one returns an inverted box and fitBounds obeys it.
		if (!b) return;
		map.fitBounds(
			[[b.west, b.south], [b.east, b.north]],
			{ padding: 60, duration: opts.animate === false ? 0 : 600, maxZoom: 10 }
		);
	}

	function setSelection(ids: string[]) {
		activeRadars = uniqueIds(ids);
		// belt-and-suspenders: call the map updates directly so we don't rely
		// solely on $effect tracking through the array reassignment.
		syncBaseSources();
		refreshRadarOverlays();
		// Auto-frame on every preset/bulk selection. Empty = user just
		// cleared, so leave the camera alone; re-fitting to identical
		// bounds is a visual no-op.
		if (activeRadars.length > 0) fitToActiveRadars();
	}
	function toggleRadar(id: string) {
		activeRadars = toggleId(activeRadars, id);
		syncBaseSources();
		refreshRadarOverlays();
	}
	function soloRadar(id: string) {
		setSelection([id]);
	}
	const selectAll = () => setSelection(selectableRadars.map((r) => r.id));
	const selectNone = () => setSelection([]);
	// The deployment's own radars, everything but the NEXRAD sites it borrows.
	const selectNetwork = () =>
		setSelection(selectableRadars.filter((r) => r.kind !== 'nexrad').map((r) => r.id));
	const selectNexrad = () =>
		setSelection(selectableRadars.filter((r) => r.kind === 'nexrad').map((r) => r.id));
	// Named after the profile ("AQPI", "XQPI"), and "network" until
	// /api/version says which one this is.
	const networkLabel = $derived(siteProfile ? siteProfile.toUpperCase() : 'network');

	// ---- periodic scan refresh ---------------------------------------------
	let scanRefresh: ReturnType<typeof setInterval>;

	// Background `pokeOverlays` runs every 2 minutes to pull fresh imagery.
	// Only frames whose picture can still change carry the cache-buster (see
	// radarRefAt), so a cycle fetches the new frames and leaves the rest of
	// the loop in memory. It is a 30 s step, so that several pages polling at
	// once share the browser's cache.
	let _forceBuster = 0;
	function _bumpForceBuster() { _forceBuster = Math.floor(Date.now() / 30_000); }
	async function pokeOverlays() {
		if (!mapAlive() || !styleReady) return;
		try {
			_bumpForceBuster();
			// Extend the timeline before repainting it. Refreshing the imagery
			// alone left the scrubber pinned to the frame list this page
			// loaded with, so the newest frame it could reach only got older.
			// The list ends in a repaint, so the frames follow from it.
			await refreshStepsInPlace();
			planFrames();
		} catch {
			// WebGL context dropped between the alive check and the mutation —
			// flip the flag so subsequent ticks bail cleanly.
			mapDead = true;
		}
	}

	// ---- element size -------------------------------------------------------
	const markerSizes = new MarkerSizes();

	/** Give the pins, dots, and names the size set in the settings. */
	function sizeMarkers(): void {
		if (map && styleReady) markerSizes.apply(map, uiScale);
	}

	$effect(() => {
		void uiScale;
		sizeMarkers();
	});

	// ---- theme swap ---------------------------------------------------------
	$effect(() => {
		const t = theme.resolved;
		if (!map) return;
		styleReady = false;
		swapBasemap(map, t, (theirs) => theme.resolved === theirs, () => {
			// These went with the old style.
			_addedOverlays.clear();
			_appliedRadarUrl.clear();
			sheets.clear();
			elevatedRings = null;
			markerSizes.forget();
			// Flip styleReady BEFORE re-adding so that refresh* fns called
			// inside addBaseSourcesAndLayers (composite, nexrad, geography,
			// terrain, stream-gauges) don't early-return on the !styleReady
			// guard — they need to actually add their sources here.
			styleReady = true;
			addBaseSourcesAndLayers(t);
			// A radar's image is added at its newest scan, which may not be
			// the time on the strip.
			void syncAllToStep();
		});
	});

	function addBaseSourcesAndLayers(t: 'light' | 'dark') {
		// A switch before the map's first load has added them already.
		if (!map || map.getSource('ranges')) return;
		tuneBasemap(map, t);
		map.addSource('ranges', { type: 'geojson', data: rangesGeo() });
		map.addLayer({
			id: 'range-fill',
			type: 'fill',
			source: 'ranges',
			paint: { 'fill-color': ['get', 'color'], 'fill-opacity': 0.05 }
		});
		map.addLayer({
			id: 'range-stroke',
			type: 'line',
			source: 'ranges',
			paint: {
				'line-color': ['get', 'color'],
				'line-width': ['case', ['get', 'active'], 1.6, 1],
				'line-opacity': ['case', ['get', 'active'], 0.9, 0.35],
				'line-dasharray': [2, 2]
			}
		});
		map.addSource('radars', { type: 'geojson', data: pointsGeo() });
		// Halo = staleness mode (yellow for ghost-up, red for hard down).
		map.addLayer({
			id: 'radar-halo',
			type: 'circle',
			source: 'radars',
			paint: {
				'circle-radius': ['case', ['get', 'active'], 14, 11],
				'circle-color': ['get', 'halo_color'],
				'circle-opacity': ['case', ['get', 'active'], 0.32, 0.16],
				'circle-stroke-color': ['get', 'halo_color'],
				'circle-stroke-width': ['case', ['get', 'active'], 2, 1.4]
			}
		});
		// Point = worst-case verdict (red for warn AND fail; the halo
		// distinguishes which). Lets a viewer read "is this radar working?"
		// in one glance: red center → it's not delivering reliable data.
		map.addLayer({
			id: 'radar-point',
			type: 'circle',
			source: 'radars',
			paint: {
				'circle-radius': ['case', ['get', 'active'], 5.5, 4],
				'circle-color': ['get', 'center_color'],
				'circle-stroke-color': PALETTE[t].canvas,
				'circle-stroke-width': 1
			}
		});
		map.addLayer({
			id: 'radar-label',
			type: 'symbol',
			source: 'radars',
			layout: {
				'text-field': ['get', 'id'],
				'text-size': ['case', ['get', 'active'], 11, 10],
				'text-offset': [0.9, 0.4],
				'text-anchor': 'left',
				'text-font': ['Stadia Regular']
			},
			paint: {
				'text-color': PALETTE[t].default,
				'text-halo-color': PALETTE[t].canvas,
				'text-halo-width': 1.2
			}
		});
		void syncAllToStep();
		refreshNexrad();
		refreshRadarOverlays();
		// Everything, because this runs on a style that has just replaced
		// the one the overlays were attached to. Their layers are gone
		// regardless of what the cache last recorded.
		void applyOverlays(t, true);
		refreshTerrain3D();
	}

	// Stream gauges: USGS sites from /api/upstream/stream_gauges. A click
	// opens the reach's flow. An R site has a larger dot, and its popup
	// shows observations with the forecast. Other river sites have a forecast alone.
	//
	// The fetches are in $lib/map/gaugeFlow, and the hydrograph is in
	// $lib/map/gaugeChart. They build markup rather than mounting a
	// component, because the popup belongs to MapLibre and may be torn
	// down at any moment.

	// The layer fetches only once its list is old, so this asks often.
	$effect(() => {
		if (!streamGaugesOn) return;
		const stop = whileVisible(() => {
			const m = map;
			if (m) void gaugeLayer.refresh(m, () => map === m && styleReady && !mapDead);
		}, 60_000);
		return () => {
			stop();
			// Turned off from the keyboard, the layer goes from under the pointer.
			markerName.clear();
		};
	});
	$effect(() => {
		if (!camerasOn) {
			// An open one would go on asking for pictures.
			if (popupCameras && placePopup?.isOpen()) placePopup.remove();
			return;
		}
		const stop = whileVisible(() => {
			const m = map;
			if (m) void cameraLayer.refresh(m, () => map === m && styleReady && !mapDead);
		}, 60_000);
		return () => {
			stop();
			markerName.clear();
		};
	});

	/** The gauge that the open popup is about, if it is about one. */
	let popupGauge = '';
	const markerName = new NameLabel((name, at) => map && new maplibregl.Popup({
		closeButton: false, closeOnClick: false, offset: 10, className: 'radar-hover-popup gauge-name'
	}).setLngLat(at).setText(name).addTo(map));

	/** The place whose cameras the open popup shows, if it shows any. */
	let popupCameras = '';

	/** Show the name of the marker under the pointer, unless something else has the pointer. */
	function onMarkerHover(e: MarkerClick): void {
		const f = e.features?.[0];
		const busy = measuring || probing || radarHoverPopup !== null;
		if (!f || busy || !canHover()) {
			markerName.clear();
			return;
		}
		const at = (f.geometry as GeoJSON.Point).coordinates as [number, number];
		const open = placePopup?.isOpen();
		if (f.layer.id === CAMERA_LAYER) {
			const { name } = cameraSite(f.properties);
			if (open && popupCameras === name) markerName.clear();
			else markerName.show(`camera ${name}`, name, at);
			return;
		}
		const gauge = f.properties as GaugeProps;
		if (open && popupGauge === gaugeKey(gauge)) markerName.clear();
		else markerName.showGauge(gauge, at);
	}

	let placePopup: maplibregl.Popup | null = null;

	/** Open a popup on the map, in place of the one before it. */
	function openPopup(
		at: [number, number], html: string, options: maplibregl.PopupOptions = {}
	): maplibregl.Popup | null {
		placePopup?.remove();
		placePopup = null;
		popupGauge = '';
		popupCameras = '';
		markerName.clear();
		if (!map) return null;
		placePopup = new maplibregl.Popup(
			{ closeButton: true, closeOnClick: true, maxWidth: '320px', ...options })
			.setLngLat(at)
			.setHTML(html)
			.addTo(map);
		return placePopup;
	}

	type MarkerClick = maplibregl.MapMouseEvent & { features?: maplibregl.MapGeoJSONFeature[] };

	/** Open the popup of the camera, the gauge, or the dam that was clicked. */
	function onPlaceClick(e: MarkerClick): void {
		const f = e.features?.[0];
		if (!f) return;
		const at = (f.geometry as GeoJSON.Point).coordinates.slice() as [number, number];
		if (f.layer.id === GAUGE_LAYER) {
			void openGauge(f.properties as GaugeProps & { status: string }, at);
		} else if (f.layer.id === CAMERA_LAYER) {
			openCameras(f.properties, at);
		} else {
			openPopup(at, damPopupHtml(f.properties as DamProps));
		}
	}

	/** Move the map just enough that all of the open popup is on it. */
	function keepPopupInView(): void {
		const popup = placePopup?.getElement()?.getBoundingClientRect();
		const room = mapDiv?.getBoundingClientRect();
		if (!map || !popup || !room) return;
		const [x, y] = panToFit(popup, room, 8);
		if (x !== 0 || y !== 0) map.panBy([x, y], { duration: 300 });
	}

	/**
	 * Bring the open popup into view when the map's flight is over.
	 *
	 * For a reader who wants less motion the flight is a jump, which is over
	 * before this is called.
	 */
	function fitPopupWhenStill(): void {
		const popup = placePopup;
		const fit = (): void => { if (popup === placePopup && popup?.isOpen()) keepPopupInView(); };
		if (map?.isMoving()) map.once('moveend', fit);
		else fit();
	}

	/** Stops the open popup's pictures. Removing the map doesn't close its popups. */
	let stopCameras: (() => void) | null = null;

	/** Open the popup of a place with cameras, and keep its pictures new while it is open. */
	function openCameras(props: Record<string, unknown>, at: [number, number]): void {
		const site = cameraSite(props);
		// MapLibre's own focus scrolls the map's box to a popup that reaches past it.
		const popup = openPopup(at, cameraPopupHtml(site),
			{ maxWidth: 'none', focusAfterOpen: false });
		const element = popup?.getElement();
		if (!popup || !element) return;
		element.querySelector<HTMLElement>('.maplibregl-popup-close-button')
			?.focus({ preventScroll: true });
		popupCameras = site.name;
		keepPopupInView();
		const stop = watchCameras(element, site);
		stopCameras = stop;
		popup.on('close', stop);
	}

	/** Open a gauge's popup, then fill in its flow. */
	async function openGauge(
		found: GaugeProps & { status: string }, at: [number, number]
	): Promise<void> {
		const props = gaugeLayer.newest(found);
		const observed = props.status === LIVE_STATUS;
		const popup = openPopup(at, gaugePopupHtml(props, observed));
		popupGauge = gaugeKey(props);
		if (!popup || (!hasForecast(props) && !observed)) return;
		await showGaugeFlow(props, observed,
			() => popup.getElement()?.querySelector('[data-slot="chart"]'));
	}

	// Terrain: elevation tiles from AWS Open Data, which the one switch
	// shows in two ways.
	//
	//   - The hillshade is a raster layer drawn before 'range-fill', so
	//     the relief sits below the overlays. A CoSMoS water depth over
	//     it reads as where the water would pool.
	//   - The 3D mesh is map.setTerrain(), and turning it on pitches the
	//     camera. Turning it off returns to the view from above.
	//
	// One source, shared. The tiles and the hillshade layer live in
	// $lib/map/layers/terrain; the mesh stays here, beside the camera
	// pitch it moves with.

	/**
	 * Make the map's terrain match `terrainOn`, without moving the camera.
	 *
	 * The pitch lives in toggleTerrain instead, because this runs at load
	 * and on every theme swap as well as on a toggle. Pitching from here
	 * flattened any saved pitch on arrival, and the `moveend` handler then
	 * persisted the flattened camera, so a pitched view could not be kept.
	 */
	function refreshTerrain3D() {
		if (!map || !styleReady) return;
		if (terrainOn) {
			ensureTerrainSource(map);
			map.setTerrain({ source: 'terrain-dem', exaggeration: 1.2 });
		} else {
			map.setTerrain(null);
			removeTerrainSourceIfUnused(map);
		}
	}

	// ---- imagery in the air, rather than painted on the hillsides -------
	//
	// MapLibre drapes a raster layer onto the terrain mesh, so with the
	// mesh on, a composite follows the slopes and a reader sees rain
	// lying on Mount Diablo. A composite is a measurement made aloft and
	// shown in plan, so the draped form states something about the data
	// that is not true.
	//
	// With the mesh on, the raster layers are hidden and the same frames
	// are drawn as flat sheets at an altitude by a custom 3D layer; see
	// $lib/map/layers/elevatedLayer. The CoSMoS composites stay draped,
	// because they show water on the ground. With the mesh off the map is flat,
	// there is nothing to drape onto, and the ordinary layers are right.

	/** How high the sheets sit. Nominal, and the reader can move it. */
	let sheetAltitudeM = $state(DEFAULT_ALTITUDE_M);

	/**
	 * The engaged tilt's actual angle, in degrees.
	 *
	 * `tiltEl` is the radar-display elevation folder, counting from 1,
	 * and the angles live on the radar. Using the folder number as an
	 * angle would put a 0.5 degree sweep at 1 degree and climb the
	 * whole surface by half a kilometer at 50 km.
	 */
	const tiltAngleDeg = $derived.by(() => {
		const angles = tiltRadarMeta?.elevations ?? null;
		if (!angles || tiltEl < 1 || tiltEl > angles.length) return null;
		const a = angles[tiltEl - 1];
		return Number.isFinite(a) ? a : null;
	});
	/** One sheet per overlay that is drawn in the air. */
	const sheets = new Map<string, ElevatedSheet>();
	/** The range rings, all of them in one layer. */
	const RINGS_LAYER = 'range-elevated';
	let elevatedRings: ElevatedRings | null = null;

	/**
	 * A hex color as the ring shader's three channels.
	 *
	 * @param hex A `#rrggbb` string, as the paint table gives them.
	 * @returns Red, green and blue from 0 to 1, black for anything
	 *     that does not parse, since a ring is better dim than absent.
	 */
	function ringColor(hex: string): [number, number, number] {
		const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
		if (!m) return [0, 0, 0];
		const n = Number.parseInt(m[1], 16);
		return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255,
			(n & 255) / 255];
	}

	/**
	 * Every range ring, at the height of the imagery it bounds.
	 *
	 * A ring whose radar has a tilt engaged goes at that beam's height
	 * at the ring's own radius, which is where the tilt's imagery ends.
	 * Every other ring goes at the nominal sheet altitude, like the
	 * composite.
	 *
	 * @returns One spec per selectable radar.
	 */
	function ringSpecs(): RingSpec[] {
		const tiltOn = tiltRadarMeta?.id ?? null;
		return selectableRadars.filter((r) => ringShown(r, isActive(r.id))).map((r) => {
			const paint = radarPaint(radarStatusOf(radarStatus, r.id));
			const on = isActive(r.id);
			return {
				ring: {
					lng: r.lon, lat: r.lat, radiusM: r.range_m,
					siteM: 0,
					elevationDeg: r.id === tiltOn ? tiltAngleDeg : null,
					mercator: r.frame_half_m !== undefined
				},
				color: ringColor(paint.verdict),
				// The draped pair this replaces, so the mesh changes the
				// ring's height and nothing about how it reads.
				opacity: on ? 0.9 : 0.35,
				fillOpacity: 0.05,
				widthPx: on ? 1.6 : 1
			};
		});
	}

	/** Put the rings in the air, or take them back to the ground. */
	function refreshRings(): void {
		if (!map || !styleReady) return;
		const want = terrainOn;
		if (want && !elevatedRings) {
			elevatedRings = new ElevatedRings(RINGS_LAYER);
			addOverlayBelowMarkers(map, elevatedRings);
		}
		if (!want && elevatedRings) {
			if (map.getLayer(RINGS_LAYER)) map.removeLayer(RINGS_LAYER);
			elevatedRings = null;
		}
		elevatedRings?.setRings(ringSpecs(), clampAltitude(sheetAltitudeM));
		// Hidden rather than removed, like the draped rasters, so the
		// mesh going off brings them back without rebuilding a source.
		for (const layer of ['range-fill', 'range-stroke']) {
			if (!map.getLayer(layer)) continue;
			map.setLayoutProperty(layer, 'visibility',
				want ? 'none' : 'visible');
		}
	}

	/** What one overlay needs to be drawn in the air. */
	interface SheetDraw {
		id: string;
		corners: Corners;
		image: TexImageSource;
		version: string;
		opacity: number;
		beam?: Beam | null;
	}

	/** Whether the composite is painted on the ground, and not on a sheet. */
	const compIsDraped = () => !terrainOn || liesOnGround(compFrame?.product ?? composite);

	/** The overlays that would otherwise be draped onto the mesh. */
	function sheetSpecs(): SheetDraw[] {
		const out: SheetDraw[] = [];
		const ring = (e: Extent): Corners => [
			{ lng: e.west, lat: e.north },
			{ lng: e.east, lat: e.north },
			{ lng: e.east, lat: e.south },
			{ lng: e.west, lat: e.south }
		];
		// The composite, from the frame the readout already holds, so
		// the sheet and the number beside the cursor can never be one
		// step apart.
		const comp = compSampler.frame;
		if (composite !== 'none' && compFrame && comp && !liesOnGround(compFrame.product)) {
			out.push({
				id: 'sheet-composite',
				corners: ring(compFrame.extent),
				image: comp,
				version: compFrame.key,
				opacity: layerOpacity.composite
			});
		}
		// A single tilt sweeps a cone, so its surface follows the beam
		// rather than lying at one height. The radar's own ground
		// elevation comes from the same mesh the terrain is drawn from,
		// so the beam starts where the dish does.
		const tiltImage = tiltEngaged ? tiltSampler.frame : null;
		if (tiltEngaged && _tiltShown && tiltImage && tiltAngleDeg !== null) {
			const siteM = map?.queryTerrainElevation(
				{ lng: _tiltShown.lng, lat: _tiltShown.lat }) ?? 0;
			out.push({
				id: 'sheet-tilt',
				corners: ring(_tiltShown.extent),
				image: tiltImage,
				version: _tiltShown.key,
				opacity: overlayOpacity,
				beam: {
					lng: _tiltShown.lng,
					lat: _tiltShown.lat,
					elevationDeg: tiltAngleDeg,
					siteM
				}
			});
			return out;
		}
		// NEXRAD first, so its sheets draw under the X-bands' as the flat
		// layers do.
		const order = [...activeRadars].sort((a, b) => Number(isNexrad(b)) - Number(isNexrad(a)));
		for (const id of order) {
			const r = radars.find((x) => x.id === id);
			// The frame the readout holds, for the reason given at the composite.
			const image = radarSamplers.get(id)?.sampler.frame;
			const key = _appliedRadarUrl.get(id);
			if (!r || !image || !key) continue;
			out.push({
				id: `sheet-radar-${id}`,
				corners: ring(frameExtent(r)),
				image,
				version: key,
				opacity: overlayOpacity
			});
		}
		return out;
	}

	/**
	 * Make the sheets and the draped layers agree with the mesh.
	 *
	 * Runs on every change that moves a frame, an opacity or the mesh,
	 * because a sheet that kept the previous frame would show imagery
	 * the time strip has already moved past.
	 */
	function refreshSheets(): void {
		if (!map || !styleReady) return;
		const want = terrainOn ? sheetSpecs() : [];
		const keep = new Set(want.map((w) => w.id));
		for (const [id, sheet] of [...sheets]) {
			if (keep.has(id)) continue;
			if (map.getLayer(id)) map.removeLayer(id);
			sheets.delete(id);
			void sheet;
		}
		for (const spec of want) {
			const full = { ...spec, altitudeM: clampAltitude(sheetAltitudeM) };
			const have = sheets.get(spec.id);
			if (have && map.getLayer(spec.id)) {
				have.update(full);
				continue;
			}
			const sheet = new ElevatedSheet(full);
			sheets.set(spec.id, sheet);
			// Under the markers, like the draped layers it replaces. A
			// custom layer added plainly goes on top of the whole style,
			// and the sheet then covered the radar pins it is supposed
			// to be imagery from.
			addOverlayBelowMarkers(map, sheet);
		}
		// The draped copies are hidden rather than removed, so turning
		// the mesh off brings them straight back without refetching a
		// frame the browser already has.
		for (const layer of ['comp-overlay-layer', 'tilt-overlay-layer',
			...activeRadars.map((id) => radarLayerId(id))]) {
			if (!map.getLayer(layer)) continue;
			const draped = layer === 'comp-overlay-layer' ? compIsDraped() : !terrainOn;
			map.setLayoutProperty(layer, 'visibility', draped ? 'visible' : 'none');
		}
	}

	$effect(() => {
		void terrainOn; void composite; void paintedTs; void activeRadars;
		void layerOpacity; void sheetAltitudeM; void styleReady; void compFrame;
		void _tiltShown; void tiltEngaged; void tiltAngleDeg;
		void radarStatus; void radars; void radarFramesAt;
		refreshSheets();
		refreshRings();
	});

	/**
	 * Flip the terrain and pitch the camera to match.
	 *
	 * Turning it on tilts to TERRAIN_PITCH so the relief reads; turning it off
	 * returns to top-down. A saved camera is left alone on load, so a view
	 * the operator pitched by hand comes back as they left it.
	 */
	function toggleTerrain() {
		terrainOn = !terrainOn;
		map?.easeTo({ pitch: terrainOn ? TERRAIN_PITCH : 0, duration: 600 });
	}

	// Burn scars — CAL FIRE perimeters, shaded by how long ago each burned.
	//
	// Age drives both the filter and the color, and it is computed in the
	// style expression from ALARM_DATE rather than baked into the file, so
	// the layer stays honest between regenerations. ALARM_DATE is the
	// ignition date in epoch milliseconds; YEAR_ alone would bucket a
	// January fire with the December one eleven months later, which is the
	// difference between inside and outside the debris-flow window.
	// The ids, the age expression and the window filter live in
	// $lib/map/burnScars. The filter is evaluated by the style and never by
	// code a test can step through, and a feature with no ALARM_DATE draws
	// at every slider position unless the `has` guard is there.
	//
	// `Date.now()` is read when the layer is built, so a tab left open for
	// days drifts. Irrelevant against a one-to-five-year scale, and the
	// alternative is re-evaluating every feature on a timer.
	const scarFilter = () => burnScarFilter(burnScarYears);

	/** Push a new slider value onto the live layers without refetching. */
	function applyBurnScarFilter() {
		if (!mapAlive() || !map || !styleReady) return;
		for (const id of [BURN_SCAR_FILL, BURN_SCAR_LINE]) {
			if (map.getLayer(id)) map.setFilter(id, scarFilter());
		}
	}

	// Compute a default bearing so the northernmost X-band/CBAND radar sits
	// at the top-left of the viewport and the southernmost at the bottom-
	// right (rotated diagonal). Asked-for 2026-05-18 ("KSCW top-left, KSCR
	// bottom-right; programmatic"). Returns 0 if we can't find two radars.
	function defaultBearingFromRadars(rs: RadarMeta[]): number {
		const xb = rs.filter((r) => r.kind === 'xband' || r.kind === 'cband');
		if (xb.length < 2) return 0;
		const north = xb.reduce((a, b) => (a.lat > b.lat ? a : b));
		const south = xb.reduce((a, b) => (a.lat < b.lat ? a : b));
		const midLat = ((north.lat + south.lat) / 2) * Math.PI / 180;
		const east = (north.lon - south.lon) * Math.cos(midLat);
		const ang = Math.atan2(east, north.lat - south.lat) * 180 / Math.PI;
		// `ang` is the bearing (deg, clockwise from north) of the
		// south→north vector. We want that vector to align with the screen
		// diagonal pointing top-left (screen angle = 315° = -45°).
		// MapLibre bearing rotates the camera clockwise; setting it to
		// (real_bearing - screen_target) achieves the alignment.
		return ang - (-45);
	}

	// ---- visual baseline probe (?diag=probe) -----------------------------
	//
	// Publishes what the map is actually showing, for the comparison in
	// `validation_tests/visual`. Slice 3 of the map console plan moves
	// this file's layers into modules, and what has to hold fixed is the
	// structure: which sources exist, which layers they feed, in what order,
	// and with what paint. A screenshot cannot see a layer inserted at the
	// wrong `beforeId`, and the imagery under it changes every few minutes
	// regardless, so pixels alone would be all noise and no signal.
	//
	// A snapshot rather than the map itself, so a harness reads this surface
	// and cannot drive it.
	interface ProbeWindow {
		__sentinelProbe?: () => Record<string, unknown> | null;
		__sentinelPanes?: Record<number, () => Record<string, unknown> | null>;
	}

	/** The fixed sources this component adds. A layer on one of these is ours. */
	const PROBE_SOURCES = [
		'comp-overlay', 'tilt-overlay', 'nexrad', 'radars', 'ranges',
		'stream-gauges', 'watersheds', 'watershed-names', 'rivers', 'river-names', 'reservoirs',
		'terrain-dem', 'burn-scars', 'cameras'
	];

	/** The per-radar overlay sources, which are named from the radar id. */
	const PROBE_RADAR_SRC = /^radar-.+-src$/;

	const probeOwns = (id: string) =>
		PROBE_SOURCES.includes(id) || PROBE_RADAR_SRC.test(id);

	/**
	 * Summarize one source, with any inline GeoJSON reduced to its shape.
	 *
	 * The watershed, reservoir, gauge and burn-scar sources carry their whole
	 * FeatureCollection inline, which is 10 MB across a capture and is data
	 * rather than structure. The feature count and the property keys answer
	 * what a capture needs, that the layer is fed from the right fetch, and
	 * they stay still while a gauge reading moves.
	 */
	function probeSource(source: unknown): unknown {
		const s = source as { type?: string; data?: unknown };
		if (s?.type !== 'geojson' || typeof s.data !== 'object' || s.data === null) {
			return source;
		}
		const fc = s.data as { type?: string; features?: { properties?: object }[] };
		const features = fc.features ?? [];
		return {
			...s,
			data: {
				type: fc.type,
				featureCount: features.length,
				propertyKeys: Object.keys(features[0]?.properties ?? {}).sort()
			}
		};
	}

	function probeSnapshot(): Record<string, unknown> | null {
		if (!map) return null;
		// Between a style swap and its load event this throws or gives nothing.
		let style: maplibregl.StyleSpecification | undefined;
		try {
			style = map.getStyle();
		} catch {
			return null;
		}
		if (!style) return null;
		const all = style.layers ?? [];
		const sources: Record<string, unknown> = {};
		for (const [id, s] of Object.entries(style.sources ?? {})) {
			if (probeOwns(id)) sources[id] = probeSource(s);
		}
		const layers: Record<string, unknown> = {};
		for (const l of all) {
			const src = (l as { source?: string }).source;
			if (src && probeOwns(src)) layers[l.id] = l;
		}
		return {
			camera: {
				center: map.getCenter().toArray(),
				zoom: map.getZoom(),
				bearing: map.getBearing(),
				pitch: map.getPitch()
			},
			// Every layer in paint order, ours and the basemap's alike. A
			// layer added at the wrong `beforeId` draws under the thing it
			// should cover, and only the order shows that.
			layerOrder: all.map((l) => l.id),
			sources,
			layers,
			terrain: style.terrain ?? null,
			state: {
				composite, moment: currentMoment, activeRadars: [...activeRadars],
				nexradEnabled, nexradSitesOn, overlayOpacity,
				layerOpacity: { ...layerOpacity }, tiltEl,
				watershedsOn, riversOn, reservoirsOn, terrainOn,
				streamGaugesOn, burnScarsOn, burnScarYears, burnScarThrough, camerasOn,
				stepIdx, stepCount: steps.length, stepsFor, playing,
				// How many of the published steps repeated a time that
				// another already held. Nonzero means the manifest is
				// malformed, which no banner says and a reader would
				// otherwise meet as a scrubber with dead positions.
				stepsDropped,
				mapDead, prefsReady,
				overlayErrors: { ...overlayErrors },
				// How many times each overlay has been torn down and built.
				// A rebuild removes the module's source and re-adds it, and
				// MapLibre re-tiles a GeoJSON source on a worker, so the
				// features blink even though the layer and the source are
				// back in the style within the frame. That blink is
				// invisible to anything sampling the style, which is why
				// this counts the cause instead.
				overlayBuilds: { ...overlayBuilds },
				frameErrors: { ...frameErrors },
				profile: siteProfile, hasRadarca
			}
		};
	}

	function publishProbe(): void {
		const w = window as unknown as ProbeWindow;
		// Both panes used to write the single name, so the second one
		// buried the first and a reader asking for "the" camera got
		// whichever pane mounted last. The keyed form answers for each,
		// which is what a mid-drag comparison needs: `data-view` carries
		// the settled camera and says nothing while a drag is running.
		if (pane === 0) w.__sentinelProbe = probeSnapshot;
		w.__sentinelPanes = { ...(w.__sentinelPanes ?? {}), [pane]: probeSnapshot };
	}

	onMount(async () => {
		// Toggles that need no vocabulary can be applied before the radar list
		// arrives; radars and composite are validated once we know what exists.
		applyPrefs(loadPrefs());
		// Both before the map is constructed: building at the right camera
		// avoids rendering the fallback view first and visibly snapping, the
		// same reason the saved camera is applied at construction below.
		const [meta, site] = await Promise.all([
			fetch('/api/radars/meta').then((r) => r.json()),
			getSite(FALLBACK_HOME)
		]);
		radars = meta;
		home = site.home;
		overlays = site.overlays;
		compExtent = site.compExtent;
		compExtentProvisional = site.compExtentProvisional;
		siteName = site.name;
		dataSource = site.dataSource;
		hasRadarca = site.hasRadarca;
		hasMount = site.hasMount;
		hasRadarDisplay = site.hasRadarDisplay;
		siteProducts = site.products;
		siteProfile = site.profile;
		// Set before the second prefs pass, so prefsVocabulary() offers this
		// deployment's moment labels. Restoring a stored "PhiDP" on XQPI
		// would otherwise keep a label its scan route answers 400 to.
		momentPrefixes = site.momentPrefixes;
		productUnits = site.productUnits;
		currentUnit = defaultUnit(unitChoices(productUnits, composite));
		if (!MOMENTS.some((m) => m.key === currentMoment)) {
			currentMoment = defaultMoment(MOMENTS) ?? currentMoment;
		}
		// Second pass, now able to drop a decommissioned radar or a renamed
		// product rather than handing a stale id to MapLibre.
		// Read before loadPrefs, which writes nothing but is the only other
		// reader of this key: the question is whether this browser has
		// been here before, not what it stored.
		let seenBefore = true;
		try {
			seenBefore = localStorage.getItem('sentinel-map-prefs') !== null;
		} catch { /* blocked storage reads as a first visit */ }
		const restored = loadPrefs(prefsVocabulary());
		applyPrefs(restored);
		// A link wins over stored prefs where it says anything, and leaves
		// the rest alone. Applied after applyPrefs for the same reason the
		// composite correction below is: applyPrefs assigns straight from
		// the restored blob, so anything set before it is handed back.
		applyLink();
		// A composite this deployment cannot place would otherwise stay
		// selected and render nothing with no explanation.
		//
		// === Load-bearing: this runs AFTER applyPrefs, not before ===
		//
		// Same trap as the overlay drops below. applyPrefs assigns `composite`
		// straight from the restored blob, so correcting it first just hands
		// the value back. On XQPI that left `comp_ref` selected, the picker
		// blank with no matching option, and `product_steps` 404ing in a loop.
		if (!placeable(composite)) composite = firstPlaceable();
		// A persisted toggle for an overlay this deployment does not have would
		// otherwise stay on and fetch a dataset for the wrong region.
		//
		// === Load-bearing: this runs AFTER applyPrefs, not before ===
		//
		// applyPrefs assigns every toggle straight from the restored blob, so
		// dropping them first just hands the value back. The toggle then reads
		// on with its row hidden, which leaves no way to turn it off.
		if (!hasOverlay('watersheds')) watershedsOn = false;
		if (!hasOverlay('rivers')) riversOn = false;
		if (!hasOverlay('reservoirs')) reservoirsOn = false;
		if (!hasOverlay('stream_gauges')) streamGaugesOn = false;
		if (!hasOverlay('burn_scars')) burnScarsOn = false;
		if (!hasOverlay('cameras')) camerasOn = false;
		// Build the map AT the saved camera rather than jumping to it after
		// load: a jumpTo here would render the default view first and visibly
		// snap, and it would also fight the fitBounds paths on slow loads.
		//
		// A link's camera outranks the stored one, the same way its product
		// and radars do, because the sender chose the view and the reader's
		// own last position is not what the link was sent to show.
		const linkCam = pendingLinkCamera;
		pendingLinkCamera = null;
		const cam = linkCam
			? { lng: linkCam.lon, lat: linkCam.lat, zoom: linkCam.zoom,
				bearing: linkCam.bearing, pitch: linkCam.pitch }
			: restored.camera;
		map = new maplibregl.Map({
			container: mapDiv,
			style: styleUrl(),
			center: cam ? [cam.lng, cam.lat] : home.center,
			zoom: cam ? cam.zoom : home.zoom,
			pitch: cam ? cam.pitch : terrainOn ? TERRAIN_PITCH : 0,
			bearing: cam ? cam.bearing : defaultBearingFromRadars(radars),
			attributionControl: { compact: true },
			// preserveDrawingBuffer is what lets the export read the canvas
			// back. Without it the drawing buffer is cleared after each
			// frame and toDataURL returns a blank image, intermittently
			// rather than always, which is the worst way for an export to
			// fail. The cost is some WebGL buffer reuse, and this map
			// already caps its tile cache and throttles decodes for the
			// same reason. MapLibre 5 moved it under canvasContextAttributes.
			canvasContextAttributes: { preserveDrawingBuffer: true },
			// Bound MapLibre's tile cache. Default is undefined → grows
			// effectively unbounded. We don't pan, so a small cap suffices.
			maxTileCacheSize: 32,
			// Stop rendering when not in viewport; the default `false` is
			// fine for foreground but doesn't help backgrounded tabs.
			refreshExpiredTiles: false
		});
		// The console owns the arrows. MapLibre's keyboard handler pans with
		// them whenever the canvas has focus, which it has as soon as anyone
		// clicks the map to read a value, so leaving it on would make one
		// press pan and step at once. Shift with an arrow and the zoom keys
		// replace what it did, routed through `paneControls`, so a keyboard
		// user loses nothing. See $lib/map/keys.
		map.keyboard.disable();
		requestAnimationFrame(() => map?.resize());
		resizeObs = new ResizeObserver(() => map?.resize());
		resizeObs.observe(mapDiv);

		// WebGL context loss handler — see mapDead comment above.
		const canvas = map.getCanvas() as HTMLCanvasElement;
		canvas.addEventListener('webglcontextlost', (ev: Event) => {
			ev.preventDefault();
			mapDead = true;
		}, false);

		// An overlay that is turned on brings layers at their own size.
		map.on('styledata', sizeMarkers);

		// Persist the camera after the user stops moving, not during — moveend
		// fires once per gesture, where `move` fires every frame.
		map.on('moveend', () => {
			if (prefsReady && isPrimary) savePrefs(currentPrefs());
		});

		map.on('load', () => {
			if (!map) return;
			// === Load-bearing: styleReady goes up BEFORE the layers go on ===
			//
			// addBaseSourcesAndLayers calls refresh* for composite, nexrad,
			// geography, terrain and stream gauges, and every one of those
			// early-returns on `!styleReady`. With the flag set
			// afterwards, a toggle restored from prefs renders nothing on
			// arrival: the panel reads ON, the map is bare, and the layer
			// appears only once something pokes it, which for a persisted
			// toggle means switching it off and on by hand.
			//
			// The theme-swap path above already orders it this way and says
			// why. This one did not, so a saved watershed or stream-gauge
			// toggle has been silently ignored at load since those layers
			// shipped.
			styleReady = true;
			addBaseSourcesAndLayers(theme.resolved);
			// Only now may the prefs writer run. Before this point the
			// component is still assembling restored state, and an early save
			// would persist a half-built snapshot over the user's real one.
			prefsReady = true;

			// === Load-bearing: paint once the style is ready ===
			//
			// Every render path early-returns on `!styleReady`. loadComposite()
			// is async, so if it finishes BEFORE the map fires 'load' its
			// syncAllToStep() call is silently dropped and no overlay is ever
			// drawn — the map sits empty until something unrelated pokes it
			// (a step change, the 120s refresher, a theme swap).
			//
			// This was latent for months and only started reproducing on
			// 2026-08-27, when memoizing /product_steps took it from ~3s
			// (upstream fetch) to ~1.5ms and loadComposite began winning the
			// race routinely. Making an API fast is exactly the kind of change
			// that converts a rare race into a permanent bug, so re-issue the
			// paint here rather than relying on who finishes first.
			syncAllToStep();
			refreshRadarOverlays();

			// Every click handler below asks `measuring` first. A click
			// while the measure tool is on is a point on the path, and
			// toggling a radar or opening a gauge popup under it would
			// both act and measure on one press.
			map.on('click', 'radar-point', (e) => {
				if (measuring) return;
				const f = e.features?.[0];
				if (!f) return;
				const p = f.properties as { id: string; clickable?: boolean };
				if (p.clickable) toggleRadar(p.id);
			});
			map.on('click', 'radar-label', (e) => {
				if (measuring) return;
				const f = e.features?.[0];
				if (!f) return;
				const p = f.properties as { id: string; clickable?: boolean };
				if (p.clickable) toggleRadar(p.id);
			});
			// One handler for all, so where a gauge covers a dam the click
			// opens the gauge, which is drawn on top, and not both.
			map.on('click', [CAMERA_LAYER, GAUGE_LAYER, 'reservoir-marker'], (e) => {
				if (!measuring) onPlaceClick(e);
			});
			map.on('click', (e) => {
				if (measuring) {
					measurePoints = [...measurePoints,
						{ lng: e.lngLat.lng, lat: e.lngLat.lat }];
					return;
				}
				// Measuring wins the click when both are on, since a
				// measurement is a sequence and a stray pin in the middle
				// of one would be a point on the path.
				if (probing) {
					sharedPins = addPin(sharedPins, e.lngLat.lng, e.lngLat.lat,
						nextPinId());
				}
			});
			for (const layer of [
				'radar-point', 'radar-label', GAUGE_LAYER, 'reservoir-marker', CAMERA_LAYER
			]) {
				map.on('mouseenter', layer, () => {
					if (map) map.getCanvas().style.cursor = 'pointer';
				});
				map.on('mouseleave', layer, () => {
					if (map) map.getCanvas().style.cursor = '';
				});
			}
			// Radar pin hover tooltip (name / scan elevations / range).
			for (const layer of ['radar-point', 'radar-label']) {
				map.on('mouseenter', layer, showRadarHover);
				map.on('mouseleave', layer, hideRadarHover);
			}
			map.on('mousemove', [CAMERA_LAYER, GAUGE_LAYER], onMarkerHover);
			map.on('mouseleave', [CAMERA_LAYER, GAUGE_LAYER], () => markerName.clear());
			map.on('movestart', () => markerName.clear());
			// Cursor readout. Sampling one pixel from a canvas already
			// drawn is cheap enough to run on every move; the frame is
			// drawn once per swap in prepareRadars.
			map.on('mousemove', (e) => {
				readAt(e.lngLat, e.point);
				// Publish the ground, not the screen point. The panes can
				// be at different sizes, and in a stacked layout the same
				// pixel is a different place in each.
				sharedCursor = { lng: e.lngLat.lng, lat: e.lngLat.lat };
			});
			map.on('mouseover', () => { hovering = true; });
			map.on('mouseout', () => {
				readoutValue = null;
				readoutAt = null;
				sharedCursor = null;
				hovering = false;
			});
			// The drawn crosshair follows the pointer from the DOM
			// rather than from MapLibre's own mousemove. During a drag
			// MapLibre takes the pointer for its gesture and stops
			// emitting mousemove, so the crosshair froze where the drag
			// began while the real cursor walked away from it, and a
			// mouseout mid-drag took it off screen entirely.
			mapDiv.addEventListener('pointermove', onPointerMove);
			mapDiv.addEventListener('pointerleave', onPointerGone);
			mapDiv.addEventListener('pointercancel', onPointerGone);
			// A drag moves the world under a still cursor, so the value
			// changes with no pointer event to report it.
			//
			// The other pane follows from here rather than from moveend,
			// which held it still until the drag was released. Two maps
			// that arrive at the same view by different routes are not
			// locked, they are a before and an after, and the one being
			// dragged is the one the reader is watching.
			map.on('move', () => {
				// Re-read the ground under the pointer rather than blanking
				// the number. A pan moves the world under a still cursor,
				// and clearing the readout meant the value went away for
				// the whole gesture and the other panes' marks stayed on
				// the ground the drag started from, which is the ground
				// the reader has just moved off.
				const still = pointerAt;
				if (hovering && still && map) {
					const at = map.unproject([still.x, still.y]);
					readAt(at, still);
					sharedCursor = { lng: at.lng, lat: at.lat };
				} else {
					readoutValue = null;
					readoutAt = null;
				}
				publishCamera();
				placePins();
				mapBearing = map?.getBearing() ?? 0;
			});
			mapBearing = map.getBearing();
			// The camera is MapLibre's, not $state, so the address bar
			// cannot follow it from an effect. moveend fires once when a
			// drag or zoom settles, which is exactly when a link should
			// be rewritten.
			map.on('moveend', () => {
				writeLinkSoon();
				publishCamera();
				settledCamera = linkCamera();
			});
			// Publish the camera the map opened at, rather than waiting for
			// the first gesture. `data-view` claims to carry what a link
			// should reproduce, and until something moved it carried a null
			// camera, so a reader on arrival saw no view at all.
			settledCamera = linkCamera();
		});

		scanRefresh = setInterval(pokeOverlays, 120_000);
		// Suspend the 120s overlay refresher AND any active play loop when
		// the tab is hidden. Without this, an open-but-backgrounded Sentinel
		// tab keeps decoding fresh PNGs in the background indefinitely,
		// which eventually wedges the tab once memory grows enough.
		visHandler = () => {
			if (document.hidden) {
				if (scanRefresh) { clearInterval(scanRefresh); scanRefresh = undefined as any; }
				// Retire the running loop without clearing `playing`, so the
				// control still reads as playing and resumes on return.
				_playLoopId++;
			} else {
				if (!scanRefresh) scanRefresh = setInterval(pokeOverlays, 120_000);
				// The timer was stopped, so what is on screen may be hours old.
				void pokeOverlays();
				if (playing) void runPlayLoop(++_playLoopId);
			}
		};
		document.addEventListener('visibilitychange', visHandler);

		// Frames arrive in bursts, so the strip is told a few times a second.
		let pending: ReturnType<typeof setTimeout> | undefined;
		const unsubscribe = frameStore().onChange(() => {
			pending ??= setTimeout(() => {
				pending = undefined;
				markReady();
			}, 200);
		});
		stopListening = () => {
			unsubscribe();
			clearTimeout(pending);
		};

		if (diag.probe) publishProbe();
	});

	let visHandler: (() => void) | undefined;
	let stopListening: (() => void) | undefined;
	onDestroy(() => {
		stopPlay();
		stopCameras?.();
		stopListening?.();
		// Svelte runs this on the server too, where there is no store.
		if (typeof window !== 'undefined') {
			frameStore().plan(slotOf('plan'), []);
			for (const layer of ['composite', 'nexrad', 'tilt',
				...[..._addedOverlays].map((id) => `radar:${id}`)]) {
				frameStore().release(slotOf(layer));
			}
		}
		if (scanRefresh) clearInterval(scanRefresh);
		mapDiv?.removeEventListener('pointermove', onPointerMove);
		mapDiv?.removeEventListener('pointerleave', onPointerGone);
		mapDiv?.removeEventListener('pointercancel', onPointerGone);
		for (const held of radarSamplers.values()) held.sampler.clear();
		radarSamplers.clear();
		resizeObs?.disconnect();
		map?.remove();
		if (visHandler) document.removeEventListener('visibilitychange', visHandler);
		if (diag.probe) delete (window as unknown as ProbeWindow).__sentinelProbe;
	});

	// Composites grouped by upstream source so a 10-item dropdown stays
	// readable. Order matches the Live page's grouped Products section.
	// AQPI's product vocabulary. Kept as the fallback for any deployment that
	// does not rename its products; `compGroups` below filters it.
	const COMPOSITE_GROUPS: { label: string; options: { key: Composite; label: string }[] }[] = [
		{
			label: '',  // top-level "Off" — no group heading
			options: [
				{ key: 'none', label: 'Off' }
			]
		},
		// Every label is unique across the whole list, not only inside
		// its group. The pane's own corner shows the selected one with
		// no group beside it, so two products called "Precip Rate",
		// which is what the radar's and the forecast's were, left the
		// map saying something true of either.
		//
		// The windows below are measured off each product's own
		// manifest rather than assumed. The two QPE products publish
		// every 2 minutes and differ in the window baked into each
		// image. The two forecast accumulations share one timebase out
		// to 5 days and differ in whether a frame carries its own rain
		// or the running total, which is the publisher's own
		// distinction: radarca's accordion calls them "Hourly
		// Accumulation" and "Total Precipitation". Hourly is its word
		// and not a reading of the manifest, whose steps widen from 60
		// to 120 and 180 minutes further out.
		{
			label: 'Radar Data',
			options: [
				{ key: 'qpe_15min',         label: 'Rain Accumulation · 15 min' },
				{ key: 'qpe_1hr',           label: 'Rain Accumulation · 1 hour' },
				{ key: 'precip_rate_radar', label: 'Rain Rate' },
				{ key: 'comp_ref',          label: 'Reflectivity · Composite' },
				{ key: 'comp_now',          label: 'Reflectivity · Nowcast' }
			]
		},
		{
			label: 'Atmospheric Forecast',
			options: [
				{ key: 'fcst_total_precip',     label: 'Forecast Rain · hourly' },
				{ key: 'fcst_total_precip_cum', label: 'Forecast Rain · cumulative' },
				{ key: 'fcst_precip_rate',      label: 'Forecast Rain Rate' },
				{ key: 'fcst_temp',             label: 'Forecast Temperature' }
			]
		},
		{
			// CoSMoS coastal-storm-modeling outputs. Bay extent only —
			// these render in a smaller bounding box than the radar /
			// forecast composites, and the picker handles that via
			// COMP_EXTENT.
			// The publisher's names. Depth and level are the pair readers
			// mix up, and their legends tell them apart: depth runs 0 to
			// 5 m, the water standing on the ground, while level runs -4
			// to 10 m, the elevation of its surface against a datum.
			label: 'CoSMoS (Bay)',
			options: [
				{ key: 'water_depth',     label: 'Water Depth' },
				{ key: 'water_level',     label: 'Water Level' },
				{ key: 'max_water_depth', label: 'Max Water Depth' },
				{ key: 'max_water_level', label: 'Max Water Level' }
			]
		}
	];

	// What the picker actually offers.
	//
	// Was a fixed list of AQPI's thirteen products, so XQPI showed CoSMoS
	// water-level layers and Bay Area forecasts it does not publish, while two
	// of its own four ids were absent from the type entirely. Now: the
	// profile's products when it renames them, otherwise the table above —
	// and in both cases only those with an extent, because a product that
	// cannot be placed can only draw nothing or draw wrong.
	const compGroups = $derived.by(() => {
		if (siteProducts) {
			const opts = siteProducts
				.filter((p) => placeable(p.id))
				.map((p) => ({ key: p.id as Composite, label: p.label }));
			return [
				{ label: '', options: [{ key: 'none' as Composite, label: 'Off' }] },
				...(opts.length ? [{ label: 'Radar Data', options: opts }] : [])
			];
		}
		return COMPOSITE_GROUPS
			.map((g) => ({ ...g, options: g.options.filter((o) => placeable(o.key)) }))
			.filter((g) => g.options.length > 0);
	});

	/**
	 * The products a key press steps through, in picker order.
	 *
	 * 'none' is left out. It is a real selection and the picker offers it,
	 * but landing on an empty map while walking the list with one key reads
	 * as the overlay having broken rather than as a choice.
	 */
	const keyProducts = $derived(
		compGroups.flatMap((g) => g.options.map((o) => o.key))
			.filter((k) => k !== 'none')
	);

	/** Move the product selection by one, wrapping. */
	function stepProductBy(step: number): void {
		if (keyProducts.length === 0) return;
		composite = stepProduct(keyProducts, composite, step) as Composite;
	}

	/** This pane's map size in CSS pixels, or zeros before it exists. */
	function mapSize(): PaneSize {
		const canvas = map?.getCanvas();
		if (!canvas) return { width: 0, height: 0 };
		return { width: canvas.clientWidth, height: canvas.clientHeight };
	}

	/**
	 * Pan by a screen offset, with no animation.
	 *
	 * Instant rather than eased, for the same reason the shared camera uses
	 * `jumpTo`: two panes easing from slightly different moments read as one
	 * of them lagging. The other pane follows through `moveend` either way.
	 */
	function panByPx(dx: number, dy: number): void {
		if (!mapAlive() || !map) return;
		map.panBy([dx, dy], { duration: 0 });
	}

	/** Change the zoom, letting MapLibre clamp it to the style's limits. */
	function zoomByDelta(dz: number): void {
		if (!mapAlive() || !map) return;
		map.setZoom(map.getZoom() + dz);
	}

	// Published by every pane, not only the primary. These acts belong to
	// the pane the pointer is over, and the second pane is the one being
	// compared against.
	$effect(() => {
		void keyProducts; void measuring;
		paneControls = {
			stepProduct: stepProductBy,
			panBy: panByPx,
			zoomBy: zoomByDelta,
			size: mapSize,
			toggleMeasure,
			undoMeasure: undoMeasurePoint,
			cancelMeasure: () => {
				if (!measuring) return false;
				toggleMeasure();
				return true;
			},
			exportImage: () => { void exportImage(); },
			reset: resetMapSettings,
			// Read through a function rather than captured, so the
			// toolbar sees the state at the moment it asks instead of
			// whatever it was when this effect last ran.
			measuring: () => measuring,
			exporting: () => exporting,
			camera: linkCamera
		};
	});

	const statusLabel = (s: string) =>
		({ pass: 'UP', fail: 'DOWN', warn: 'WARN', error: 'ERR', skip: '—' })[s] ?? s.toUpperCase();
</script>

<div class="flex h-full min-h-[420px] w-full flex-col">
	<!-- map area -->
	<!-- data-readout-frame says which radar's frame the cursor readout is
	     holding and at what size, or is absent when it holds none. A run of
	     validation_tests/visual/shoot_readout.py that finds no value can
	     then tell a clear sky from a broken sampler, which otherwise look
	     identical: on a quiet day an X-band frame is 0.3% opaque and a grid
	     of hover points lands on nothing. -->
	<!-- data-view carries what a link should be able to reproduce, so
	     validation_tests/visual/shoot_permalink.py can compare the console
	     a link came from against the one it reopened. Reading it off the
	     panel instead meant scraping checkbox rows, which returned an
	     empty list and made the comparison pass by comparing nothing to
	     nothing. -->
	<div
		class="relative flex-1"
		data-view={JSON.stringify({
			product: composite,
			moment: currentMoment,
			unit: currentUnit,
			// The frame the imagery is at, not the one the scrubber says.
			// In compare mode the follower pane moved its scrubber and
			// kept its old imagery, and only this tells the two apart.
			frame: paintedTs,
			// The step this pane settled on, which is the nearest frame its
			// own product has to the shared time. It differs from `frame`
			// only while a load is in flight.
			step: steps[stepIdx]?.ts ?? null,
			// The frames this pane was actually served, under the probe
			// flag only. A harness fetching the manifest itself fetches it
			// at a different moment, and on 2026-11-21 a pane held a list
			// ending 11 hours back while the API answered with a current
			// one. Holding the pane to a list it never saw blames it for
			// what it was given.
			stepTimes: diag.probe ? steps.map((s) => s.ts ?? null) : undefined,
			// What the pane says about that difference, so a harness can
			// check the mark is on screen and not only in the markup.
			offset: frameOffset,
			radars: [...activeRadars].sort(),
			overlays: overlayNames().sort(),
			// Rounded to the places a link keeps, so two panes locked to
			// each other read as equal rather than differing in the last
			// bit of a float.
			camera: settledCamera
				? [Number(settledCamera.lon.toFixed(5)),
					Number(settledCamera.lat.toFixed(5)),
					Number(settledCamera.zoom.toFixed(2))]
				: null
		})}
		data-readout-frame={readoutFrame && sampler.size
			? `${readoutFrame.radar} ${sampler.size.width}x${sampler.size.height}`
			: undefined}
		data-readout-composite={compFrame && compSampler.size
			? `${compFrame.product} ${compSampler.size.width}x${compSampler.size.height}`
			: undefined}
		data-readout-ramp={activeRamp ? activeRamp.label : undefined}
	>
		<!-- cursor-none so the drawn crosshair is the pointer rather than
		     a second mark beside it. MapLibre's own grab/grabbing cursors
		     are set on the canvas, so this has to win over them. -->
		<div
			bind:this={mapDiv}
			bind:clientWidth={mapWidth}
			bind:clientHeight={mapHeight}
			style:--map-width="{mapWidth}px"
			style:--map-height="{mapHeight}px"
			class="h-full w-full [&_.maplibregl-canvas-container]:!cursor-none [&_canvas]:!cursor-none"
		></div>
		{#if compare}
			<!-- Which pane this is. Two maps of the same area are otherwise
			     indistinguishable in a screenshot or a handover, and the
			     dock drives only one of them at a time. -->
			<div
				data-pane-label
				class="num pointer-events-none absolute left-3 top-3 z-20 rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-canvas)]/90 uppercase tracking-wider text-[var(--color-faint)] shadow-lg backdrop-blur"
				style="font-size: {scaled(12, uiScale)}px;
				       padding: {scaled(3, uiScale)}px {scaled(7, uiScale)}px"
			>
				{paneLetter} · {compositeMenuValue}
				<!-- When this pane's nearest frame is not the time under the
				     strip. Two panes an hour apart are as convincing as two
				     a minute apart, and the strip shows one time for both. -->
				{#if frameOffset}
					<span
						data-frame-offset
						class="ml-1 text-[var(--color-warn)]"
					>{frameOffset}</span>
				{/if}
			</div>
		{/if}

		<!-- The heading, and a way back to north. Top right, which is now
		     its own corner: the controls that used to be docked there sit
		     in the console's dock, beside the map. -->
		<div class="absolute right-3 top-3 z-20">
			<MapCompass bearing={mapBearing} scale={uiScale} onreset={faceNorth} />
		</div>

		<!-- The same ground the pointer is over, marked on every pane
		     with that pane's own reading, including the pane the pointer
		     is in. That one used to show the system arrow while the
		     others showed this crosshair, so the reader had to work out
		     which mark was theirs before reading the numbers beside the
		     other two. The system cursor is hidden under it. -->
		{#if followAt || (hovering && pointerAt)}
			{@const mark = followAt ?? pointerAt}
			<div
				data-cursor-follow={followAt ? '' : undefined}
				data-cursor-self={followAt ? undefined : ''}
				class="pointer-events-none absolute z-30"
				style="left: {mark?.x ?? 0}px; top: {mark?.y ?? 0}px;"
			>
				<svg
					width={scaled(28, uiScale)}
					height={scaled(28, uiScale)}
					viewBox="-14 -14 28 28"
					class="-translate-x-1/2 -translate-y-1/2"
					aria-hidden="true"
				>
					<line x1="-11" y1="0" x2="-4" y2="0" stroke="var(--color-bright)" stroke-width="1.25" />
					<line x1="4" y1="0" x2="11" y2="0" stroke="var(--color-bright)" stroke-width="1.25" />
					<line x1="0" y1="-11" x2="0" y2="-4" stroke="var(--color-bright)" stroke-width="1.25" />
					<line x1="0" y1="4" x2="0" y2="11" stroke="var(--color-bright)" stroke-width="1.25" />
					<circle r="1.5" fill="var(--color-bright)" />
				</svg>
				{#if followValue && followAt}
					<span
						data-cursor-follow-value
						class="num absolute left-4 top-[-0.4rem] whitespace-nowrap rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-canvas)]/95 text-[var(--color-default)] shadow-lg backdrop-blur"
						style="font-size: {scaled(12, uiScale)}px;
						       padding: {scaled(2, uiScale)}px {scaled(6, uiScale)}px"
					>{followValue}</span>
				{/if}
			</div>
		{/if}

		<!-- Pinned probes. Drawn whether or not the tool is still on: the
		     pin is the measurement, and turning the tool off means "stop
		     adding", not "throw away what I pinned". Each carries this
		     pane's own reading, so one pin across three panes compares
		     three products at one place. Click one to take it off. -->
		{#each pinMarks as mark (mark.id)}
			<button
				type="button"
				data-probe-pin={mark.id}
				data-probe-value={mark.value}
				title="{mark.value ?? 'nothing to read here'} · click to remove"
				aria-label="Probe {mark.label}, {mark.value ?? 'no reading'}. Activate to remove."
				class="absolute z-30 -translate-x-1/2 -translate-y-1/2"
				style="left: {mark.x}px; top: {mark.y}px"
				onclick={() => { sharedPins = removePin(sharedPins, mark.id); }}
			>
				<svg
					width={scaled(22, uiScale)}
					height={scaled(22, uiScale)}
					viewBox="-11 -11 22 22"
					aria-hidden="true"
				>
					<!-- A ring rather than a filled dot, so the color the
					     reading came from is still visible inside it. -->
					<circle
						r="7"
						fill="none"
						stroke="var(--color-canvas)"
						stroke-width="3.5"
					/>
					<circle
						r="7"
						fill="none"
						stroke="var(--color-accent)"
						stroke-width="1.5"
					/>
					<circle r="1.5" fill="var(--color-accent)" />
				</svg>
				<span
					class="num absolute whitespace-nowrap rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-canvas)]/95 text-[var(--color-bright)] shadow-lg backdrop-blur"
					style="left: {scaled(14, uiScale)}px;
					       top: {scaled(-6, uiScale)}px;
					       font-size: {scaled(12, uiScale)}px;
					       padding: {scaled(2, uiScale)}px {scaled(5, uiScale)}px"
				>
					<span class="text-[var(--color-faint)]">{mark.label}</span>
					{mark.value ?? '—'}
				</span>
			</button>
		{/each}

		<!-- Provisional-georeferencing marker. The composite overlay is placed
		     from an ASSUMED extent on this deployment — the publisher supplies
		     no bounds — so the pixels may sit kilometres from where the rain
		     actually fell. A placed overlay is pixel-for-pixel as convincing
		     as a surveyed one, which is exactly why this has to be said on the
		     map rather than only in a comment.
		     Bottom-left, unlike the stale banner: that one is about data an
		     operator must not act on at all, this is about data that is real
		     but whose POSITION is unverified. Non-interactive. -->
		<!-- Cursor readout. Follows the pointer rather than sitting in a
		     corner, because a number far from the thing it describes is one
		     the reader has to pair up by eye. Offset up and right of the
		     cursor so it never sits under it. Non-interactive, so it cannot
		     swallow a click or a drag on the map. -->
		{#if readoutValue && readoutAt}
			<div
				data-readout
				class="pointer-events-none absolute z-30 -translate-y-full rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-canvas)]/95 shadow-lg backdrop-blur"
				style="left: {readoutAt.x + 12}px; top: {readoutAt.y - 8}px;
				       padding: {scaled(2, uiScale)}px {scaled(6, uiScale)}px"
				title={readoutValue === OFF_SCALE
					? 'The frame is painted here and the paint is not on this '
						+ 'scale. The composite images carry their own basemap '
						+ 'linework and background, which are not data.'
					: (readoutRamp ? readoutHint(readoutRamp) ?? '' : '')}
			>
				<span
					class="num {readoutValue === OFF_SCALE
						? 'text-[var(--color-faint)]'
						: 'text-[var(--color-bright)]'}"
					style="font-size: {scaled(12, uiScale)}px"
					>{readoutValue}</span
				>
			</div>
		{/if}
		<!-- Bottom-left stack. The legend and the provisional-bounds note
		     share one column so they cannot land on top of each other; the
		     note is conditional and the legend appears only for a measured
		     radar and moment, so either may be the only one present. -->
		<div class="pointer-events-none absolute bottom-3 left-3 z-20 flex max-w-[60%] flex-col gap-2">
		{#if measuring}
			<!-- Shown as soon as the tool is on, with no points yet, so the
			     reader is told what to do rather than left with a crosshair
			     and no explanation. -->
			<div
				data-measure-readout
				class="rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-canvas)]/92 px-2 py-1.5 shadow-lg backdrop-blur"
			>
				<div class="mb-1 flex items-baseline gap-2">
					<span class="text-[12px] uppercase tracking-[0.18em] text-[var(--color-muted)]">
						Measure
					</span>
					<span class="text-[12px] text-[var(--color-faint)]">
						click to add a point · Backspace undoes · Esc stops
					</span>
				</div>
				{#if measureLegs.length === 0}
					<div class="num text-[12px] text-[var(--color-faint)]">
						{measurePoints.length === 1
							? 'one point placed, click again for a distance'
							: 'no points yet'}
					</div>
				{:else}
					{#each measureLegs as leg, i (i)}
						<div class="num text-[12px] text-[var(--color-default)]">
							<span class="text-[var(--color-faint)]">{i + 1}.</span>
							{formatDistance(leg.km)}
							<span class="text-[var(--color-muted)]">
								{formatBearing(leg.bearing)}
							</span>
						</div>
					{/each}
					{#if measureLegs.length > 1}
						<div class="mt-0.5 border-t border-[var(--color-border)] pt-0.5 num text-[12px] text-[var(--color-bright)]">
							total {formatDistance(measureTotalKm)}
						</div>
					{/if}
				{/if}
			</div>
		{/if}
		{#if activeRamp}
			<!-- Only for a pair ramps/data/coverage.json records as measured
			     against real frames. A legend for an unmeasured ramp would
			     name values the overlay is not painting, and would look
			     exactly like a correct one. -->
			<!-- 280 px rather than 200. A 22-block bar at 200 gave each
			     block 8 px and fit four numbers along the axis, which is
			     a picture of a scale rather than one a value can be read
			     off. max-w-full keeps it inside a narrow pane. -->
			<div
				class="max-w-full"
				style="width: {scaled(280, uiScale)}px"
				title={readoutHint(activeRamp) ?? ''}
			>
				<MapLegend ramp={activeRamp} scale={uiScale} />
			</div>
		{/if}
		{#if composite !== 'none' && compExtentProvisional.includes(composite)}
			<div>
				<div class="rounded-sm border border-[var(--color-warn)]/70 bg-[var(--color-canvas)]/90 px-2 py-1 shadow-lg backdrop-blur">
					<div class="num text-[12px] uppercase tracking-wider text-[var(--color-warn)]">
						⚠ Overlay position provisional
					</div>
					<div class="num mt-0.5 text-[12px] text-[var(--color-muted)]">
						Bounds assumed from the radar's range ring; not supplied by the publisher.
					</div>
				</div>
			</div>
		{/if}
		</div>
		<!-- Stale-unit banner. Centered with the stale-composite one and for
		     the same reason: the hazard is reading seven-week-old rainfall
		     as current, and a marker in the corner would not stop it. This
		     needs its own banner because the stale-composite banner reads
		     the backend's L1 verdict, and the L1 checks read the canonical
		     unit by design, so they stay green while a stale alternate unit
		     is on screen. Non-interactive. -->
		{#if unitWarning}
			<div class="pointer-events-none absolute left-1/2 top-3 z-20 -translate-x-1/2 max-w-[92%]">
				<div data-unit-banner class="rounded-sm border border-[var(--color-warn)] bg-[var(--color-warn)]/[0.14] px-3 py-1.5 text-center shadow-xl backdrop-blur">
					<div class="text-[12px] font-semibold uppercase tracking-wider text-[var(--color-warn)]">
						⚠ {currentUnit} {unitWarning}
					</div>
					<div class="mt-0.5 num text-[12px] text-[var(--color-default)]">
						{productLabel(composite)} still publishes {unitOptions[0]?.key ?? 'its canonical unit'}. These frames are whatever was last written in {currentUnit}.
					</div>
				</div>
			</div>
		{/if}
		<!-- Stale-composite banner. Deliberately centerd over the map rather
		     than tucked in a corner: the failure this guards against is an
		     operator reading a 50-day-old inundation frame as current, and a
		     subtle marker would not stop that. Non-interactive so it never
		     blocks map controls. -->
		{#if compositeStale}
			<div class="pointer-events-none absolute left-1/2 top-3 z-20 -translate-x-1/2 max-w-[92%]">
				<div class="rounded-sm border border-[var(--color-warn)] bg-[var(--color-warn)]/[0.14] px-3 py-1.5 text-center shadow-xl backdrop-blur">
					<div class="text-[12px] font-semibold uppercase tracking-wider text-[var(--color-warn)]">
						<!-- The age is omitted while the step list still describes the
						     product selected a moment ago, since it would be that
						     one's age. The warning itself is not withheld for it. -->
						⚠ Not current{compositeAgeH !== null ? ` — ${humanAge(compositeAgeH)} old` : ''}
					</div>
					<div class="mt-0.5 text-[12px] num text-[var(--color-default)]">
						{productLabel(composite)} last updated {stepLabel || '—'}. Upstream stopped publishing; this is not live data.
					</div>
				</div>
			</div>
		{/if}

	<!-- THE DISPLAY CONTROLS, as the contents of the bar's menus.
	     Each was a section of the 280 px panel that used to be docked in
	     this pane's corner, and each is unchanged from it: the panel's
	     own chrome is what went, not the controls inside it. Declared as
	     snippets so the bar below can render whichever one is open, in
	     one place, at the width of the pane rather than of a button. -->
	<!-- Place search, over this deployment's own datasets. See
	     $lib/map/search for why there is no geocoder behind it.
	     Drawn in the toolbar rather than in the dock, because finding a
	     place moves the camera and the cameras are locked together, so
	     it is the console's control and not one pane's. The pane that
	     the dock drives owns it, for the same reason that pane owns the
	     product picker, and it stays while the dock is closed. -->
	{#if hasSearch}
		<div
			use:portal={'[data-toolbar-search-slot]'}
			class="relative w-[min(21rem,41vw)]"
		>
			<input
				bind:this={searchInput}
				data-place-search
				type="search"
				placeholder={hasOverlay('cameras') ? 'find a river, lake, dam, gauge, camera, or radar'
					: hasOverlay('rivers') ? 'find a river, lake, dam, gauge, or radar'
					: 'find a radar or burn scar'}
				aria-label="Find a place on the map"
				class="w-full rounded-sm border border-[var(--color-border-control)] bg-[var(--color-surface)] px-2 py-1 text-[12px] text-[var(--color-bright)] placeholder:text-[var(--color-faint)] focus:border-[var(--color-info)] focus:outline-none"
				value={searchText}
				oninput={(e) => {
					searchText = (e.target as HTMLInputElement).value;
					searchHit = -1;
					searchOpen = true;
					void loadSearchPlaces();
				}}
				onfocus={() => { searchOpen = true; void loadSearchPlaces(); }}
				onkeydown={onSearchKey}
			/>
			{#if searchOpen && searchText.trim().length > 0}
				<div
					data-search-results
					class="absolute left-0 right-0 top-[calc(100%+0.25rem)] z-50 max-h-[min(24rem,60vh)] overflow-y-auto rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-surface)] shadow-xl"
				>
					{#if searchHits.length === 0}
						<!-- Says what is searched, so a miss reads as "not in
						     these datasets" rather than as a broken box. -->
						<div class="px-2 py-1.5 text-[12px] text-[var(--color-muted)]">
							{#if searchLoading}
								Loading the places on this map…
							{:else}
								No match among the {listOf(searchKinds)} on this map.
							{/if}
						</div>
					{:else}
						{#each searchHits as hit, i (hit.entry.kind + hit.entry.id)}
							<button
								class="flex w-full items-baseline gap-2 px-2 py-1.5 text-left text-[12px] {i === searchHit
									? 'bg-[var(--color-elevated)] text-[var(--color-bright)]'
									: 'text-[var(--color-default)] hover:bg-[var(--color-elevated)]'}"
								onclick={() => goToPlace(hit.entry)}
							>
								<span class="min-w-0 flex-1">
									<span class="block">{hit.entry.name}</span>
									{#if hit.entry.detail}
										<span class="block text-[var(--color-muted)]">
											{hit.entry.detail}
										</span>
									{/if}
								</span>
								<span class="shrink-0 uppercase tracking-wider text-[var(--color-muted)]">
									{hit.entry.kind}
								</span>
							</button>
						{/each}
					{/if}
					{#if searchMatches.length > searchHits.length}
						<div class="border-t border-[var(--color-border)] px-2 py-1.5 text-[12px] text-[var(--color-muted)]">
							{searchMatches.length - searchHits.length} more. Add a word, such as a town
							or a watershed, to narrow the list.
						</div>
					{/if}
					{#if searchMissing.length > 0}
						<div class="border-t border-[var(--color-border)] px-2 py-1.5 text-[12px] text-[var(--color-warn)]">
							Couldn't load the {listOf(searchMissing)}, so this list leaves them out.
						</div>
					{/if}
				</div>
			{/if}
		</div>
	{/if}

	{#snippet compositeBody()}
		<!-- Composite — dropdown picker (5 products + Off) -->
		<div class="px-3 py-2">
			<div class="mt-1 flex items-center gap-2">
				<span
					class="inline-block h-2 w-2 rounded-full {composite !== 'none'
						? 'bg-[var(--color-info)]'
						: 'bg-[var(--color-faint)]'}"
					aria-hidden="true"
				></span>
				<!-- Named, because a harness reaching for "the second select on
				     the page" got the playback speed and left both panes on
				     one product while reporting that it had switched them.
				     min-w-0, because a select is as wide as its longest option,
				     and an option marked "not updating" pushed the panel into a
				     sideways scroll. -->
				<select
					data-product-select
					aria-label="Product"
					class="min-w-0 flex-1 rounded-sm border border-[var(--color-border-control)] bg-[var(--color-surface)] px-2 py-1 text-[12px] num text-[var(--color-bright)] focus:outline-none focus:border-[var(--color-info)]"
					value={composite}
					onchange={(e) => (composite = (e.target as HTMLSelectElement).value as Composite)}
					title="Choose the composite overlay to render on the map"
				>
					{#each compGroups as g}
						{#if g.label}
							<optgroup label={g.label}>
								{#each g.options as opt}
									<!-- Mark products whose L1 check is unhealthy, so a stale
									     composite is visible BEFORE it's selected. -->
									<option value={opt.key}>{opt.label}{staleProducts[opt.key] ? '  ⚠ not updating' : ''}</option>
								{/each}
							</optgroup>
						{:else}
							{#each g.options as opt}
								<option value={opt.key}>{opt.label}{staleProducts[opt.key] ? '  ⚠ not updating' : ''}</option>
							{/each}
						{/if}
					{/each}
				</select>
			</div>
			<!-- Unit, for a product published in more than one. A unit whose
			     subtree the backend last saw stale is still offered, since
			     the step list it returns carries its own timestamps and the
			     stale banner reads them, but it says so on the button
			     rather than letting the reader find out from the banner
			     after switching. -->
			{#if unitOptions.length > 1}
				<div class="mt-1.5 flex items-center gap-1.5">
					<span class="num text-[12px] uppercase tracking-wider text-[var(--color-faint)]">unit</span>
					<div class="flex flex-1 gap-px overflow-hidden rounded-sm border border-[var(--color-border-strong)]">
						{#each unitOptions as u (u.key)}
							<button
								class="num flex-1 py-0.5 text-[12px] font-medium transition-colors {currentUnit === u.key
									? 'bg-[var(--color-ok)]/20 text-[var(--color-bright)] ring-1 ring-inset ring-[var(--color-ok)]/70'
									: 'text-[var(--color-muted)] hover:bg-[var(--color-elevated)]/50 hover:text-[var(--color-default)]'}"
								title={unitTitle(u)}
								onclick={() => pickUnit(u.key)}
							>
								{u.key}{u.live ? '' : ' ⚠'}
							</button>
						{/each}
					</div>
				</div>
				{#if unitWarning}
					<div data-unit-warning class="num mt-1 text-[12px] text-[var(--color-warn)]">
						⚠ {currentUnit} {unitWarning}
					</div>
				{/if}
			{/if}
		</div>
	{/snippet}

	{#snippet referenceBody()}
		<!-- NEXRAD — single row toggle -->
		<button
			class="flex items-center justify-between border-y border-[var(--color-border)] px-3 py-2 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
			onclick={() => (nexradEnabled = !nexradEnabled)}
		>
			<span class="flex items-center gap-2">
				<span
					class="inline-block h-2 w-2 rounded-full {nexradEnabled
						? 'bg-[var(--color-info)]'
						: 'bg-[var(--color-faint)]'}"
				></span>
				<span class="text-[var(--color-default)]">NEXRAD</span>
			</span>
			<span class="num text-[12px] {nexradEnabled ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
				{nexradEnabled ? 'ON' : 'OFF'}
			</span>
		</button>

		<HydrologyControls
			{overlays}
			bind:rivers={riversOn} bind:dams={reservoirsOn}
			bind:gauges={streamGaugesOn} bind:watersheds={watershedsOn}
			flowKey={gaugesRanked}
		/>
		{#if hasOverlay('cameras')}
		<CameraControls bind:on={camerasOn} />
		{/if}
		<div class="px-3 pt-2 pb-1">
			<span class="label">Land</span>
		</div>
		<button
			class="flex items-center justify-between px-3 py-1.5 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
			onclick={toggleTerrain}
			title="Shaded relief in 3D. Pitches the camera and puts the basemap on an elevation mesh. The radar imagery is drawn as a flat sheet in the air above it rather than draped on it, because a composite is measured aloft and is not a property of the ground. The CoSMoS water level and depth stay on the ground."
		>
			<span class="flex items-center gap-2">
				<span
					class="inline-block h-2 w-2 rounded-full {terrainOn
						? 'bg-[var(--color-info)]'
						: 'bg-[var(--color-faint)]'}"
				></span>
				<span class="text-[var(--color-default)]">Terrain</span>
			</span>
			<span class="num text-[12px] {terrainOn ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
				{terrainOn ? 'ON' : 'OFF'}
			</span>
		</button>
		{#if terrainOn}
			<!-- How high the imagery floats. The height is nominal, because a
			     composite is a column maximum or a lowest unblocked tilt
			     depending on the product and so has no one altitude. A single
			     tilt is drawn on its own 4/3-earth beam instead and ignores
			     this. Both facts used to be printed under the slider; they
			     read as hedging in a panel, so they live here. -->
			<div class="flex items-center gap-2 px-3 pb-1 pt-0.5">
				<span class="w-[4.2rem] shrink-0 text-[12px] uppercase tracking-wider text-[var(--color-muted)]">
					sheet
				</span>
				<input
					type="range"
					min={MIN_ALTITUDE_M}
					max={MAX_ALTITUDE_M}
					step="250"
					data-sheet-altitude
					value={sheetAltitudeM}
					oninput={(e) => {
						sheetAltitudeM = clampAltitude(
							Number((e.target as HTMLInputElement).value));
					}}
					class="flex-1 accent-[var(--color-ok)]"
					title="how high the radar imagery floats above the ground"
					aria-label="imagery sheet altitude"
				/>
				<span class="num w-[3.4rem] text-right text-[12px] text-[var(--color-muted)]">
					{(sheetAltitudeM / 1000).toFixed(2)} km
				</span>
			</div>
		{/if}
		{#if hasOverlay('burn_scars')}
		<!-- Burn scars, with the age window below it. The slider shows only
		     while the layer is on: out of context it reads as a control over
		     something else in the Geography group. -->
		<button
			class="flex items-center justify-between px-3 py-1.5 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
			onclick={() => (burnScarsOn = !burnScarsOn)}
			title="CAL FIRE perimeters, shaded by how long ago each burned. Intense rain over a recent scar is the debris-flow case."
		>
			<span class="flex items-center gap-2">
				<span
					class="inline-block h-2 w-2 rounded-full {burnScarsOn
						? 'bg-[var(--color-info)]'
						: 'bg-[var(--color-faint)]'}"
				></span>
				<span class="text-[var(--color-default)]">Burn scars</span>
			</span>
			<span class="num text-[12px] {burnScarsOn ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
				{burnScarsOn ? 'ON' : 'OFF'}
			</span>
		</button>
		{#if burnScarsOn}
		<div class="flex items-center gap-2 px-3 pb-1 pt-0.5">
			<span class="text-[12px] text-[var(--color-faint)]">age</span>
			<input
				type="range"
				min={BURN_SCAR_YEARS_MIN}
				max={BURN_SCAR_YEARS_MAX}
				step="1"
				value={burnScarYears}
				oninput={(e) => (burnScarYears = Number((e.target as HTMLInputElement).value))}
				class="flex-1 accent-[var(--color-warn)]"
				title="oldest scar to draw, in years since ignition"
				aria-label="burn scar age window, in years"
			/>
			<span class="num w-[3.2rem] text-right text-[12px] text-[var(--color-muted)]">
				≤{burnScarYears} yr
			</span>
		</div>
		{#if burnScarThrough}
			<!-- CAL FIRE publishes a season the following spring, so the year in
			     progress is always missing. Without this line an empty recent
			     window reads as "no fires" rather than as a data lag. -->
			<p class="px-3 pb-2 text-[12px] leading-tight text-[var(--color-faint)]">
				perimeters through {burnScarThrough}
			</p>
		{/if}
		{/if}
		<div class="border-b border-[var(--color-border)]"></div>
		{/if}
	{/snippet}

	{#snippet momentBody()}
		<div class="px-3 pt-2 pb-1">
			<!-- moment tabs inline. Selected state uses filled OK-tinted
			     background + bold text — the previous underline+color-only
			     treatment was too subtle to read at a glance (2026-05-18). -->
			<div
				data-moments
				class="mt-1 flex gap-px rounded-sm border border-[var(--color-border-strong)] overflow-hidden"
			>
				{#each shownMoments as m (m.key)}
					<button
						class="num flex-1 py-1 text-[12px] font-medium transition-colors {currentMoment === m.key
							? 'bg-[var(--color-ok)]/20 text-[var(--color-bright)] ring-1 ring-inset ring-[var(--color-ok)]/70'
							: 'text-[var(--color-muted)] hover:bg-[var(--color-elevated)]/50 hover:text-[var(--color-default)]'}"
						aria-pressed={m.key === currentMoment}
						title={m.full}
						onclick={() => { currentMoment = m.key; }}
					>
						{m.short}
					</button>
				{/each}
			</div>
			<div class="mt-1 text-[12px] text-[var(--color-faint)] num text-center">
				moment: <span class="text-[var(--color-bright)]">{MOMENTS.find((m) => m.key === currentMoment)?.full ?? currentMoment}</span>
			</div>

			<!-- Tilt (elevation) selector, only when exactly one X-band radar
			     is active. "Processed scan" is the backend's own Chivo frame,
			     read off the mount where the deployment has one and from
			     radarca otherwise. It was labeled "Default (RadarCA)", which
			     read as the imagery coming from radarca on a deployment that
			     never fetched it there. 1..4 are radar-display's per-elevation
			     PPIs.
			     Hidden without radar-display, where every elevation in this
			     control is dead. It listed FLOW's four swept elevations, none
			     of which it could fetch. -->
			{#if tiltRadarMeta && hasRadarDisplay}
				<div class="mt-2 flex items-center gap-2">
					<span class="num text-[12px] text-[var(--color-muted)] uppercase tracking-wider">tilt</span>
					<select
						data-tilt-select
						aria-label="Tilt"
						class="min-w-0 flex-1 rounded-sm border border-[var(--color-border-control)] bg-[var(--color-surface)] px-2 py-1 text-[12px] num text-[var(--color-bright)] focus:outline-none focus:border-[var(--color-info)]"
						value={tiltEl}
						onchange={(e) => {
							tiltEl = Number((e.target as HTMLSelectElement).value);
							if (tiltEl >= 1) {
								// Tilt drives the time strip on radar-display's
								// 14-min/7-frame timebase; the composite runs on
								// radarca's hour-long one. Turn the composite off so
								// the scrubber isn't ambiguous.
								composite = 'none';
							}
						}}
						title={tiltTitle}
					>
						<option value={0}>Processed scan</option>
						{#each tiltRadarMeta.elevations ?? [] as ang, i}
							<option value={i + 1}>{ang}° EL</option>
						{/each}
					</select>
				</div>
			{/if}
		</div>

	{/snippet}

	{#snippet radarsBody()}
		<!-- Quick filters — text links, not buttons -->
		<div class="flex gap-3 px-3 py-1 text-[12px] text-[var(--color-faint)]">
			<button class="hover:text-[var(--color-bright)] uppercase tracking-wider" data-preset="network" onclick={selectNetwork}>{networkLabel}</button>
			{#if nexradSelectable}
				<button class="hover:text-[var(--color-bright)] uppercase tracking-wider" data-preset="nexrad" onclick={selectNexrad}>nexrad</button>
			{/if}
			<button class="hover:text-[var(--color-bright)] uppercase tracking-wider" data-preset="all" onclick={selectAll}>all</button>
			<button class="ml-auto hover:text-[var(--color-fail)] uppercase tracking-wider" data-preset="clear" onclick={selectNone}>clear</button>
		</div>

		<!-- Per-radar rows — full-row click toggles, solo on hover -->
		<ul class="border-t border-[var(--color-border)]">
			{#each selectableRadars as r}
				{@const st = radarStatusOf(radarStatus, r.id)}
				{@const checked = isActive(r.id)}
				<!-- The row's toggle is a real button inside the item, and solo
				     its sibling: an item with role="button" is not a list item,
				     and it held the solo button inside itself. -->
				<li
					class="group relative border-b border-[var(--color-border)]/60 transition-colors {checked
						? 'bg-[var(--color-elevated)]/40'
						: 'hover:bg-[var(--color-elevated)]/25'}"
				>
					<button
						type="button"
						class="flex w-full cursor-pointer items-center gap-2 px-3 py-1.5 text-left text-[12px]"
						aria-pressed={checked}
						onclick={() => toggleRadar(r.id)}
					>
					<!-- check mark indicator -->
					<span
						class="inline-flex h-3 w-3 items-center justify-center rounded-[2px] border {checked
							? 'border-[var(--color-ok)] bg-[var(--color-ok)]/20 text-[var(--color-ok)]'
							: 'border-[var(--color-border-strong)] text-transparent'}"
					>
						<svg viewBox="0 0 10 10" width="8" height="8" fill="none" stroke="currentColor" stroke-width="2">
							<polyline points="2,5 4,7 8,3" />
						</svg>
					</span>
					<!-- status dot -->
					<span
						class="inline-block h-1.5 w-1.5 rounded-full"
						style="background:{verdictColor(st)}"
					></span>
					<!-- id -->
					<span class="num flex-1 text-[var(--color-bright)] tracking-wide">{r.id}</span>
					<!-- status word -->
					<span
						class="text-[12px] uppercase tracking-wider {st === 'pass'
							? 'text-[var(--color-ok)]'
							: st === 'fail'
								? 'text-[var(--color-fail)]'
								: st === 'warn'
									? 'text-[var(--color-warn)]'
									: 'text-[var(--color-muted)]'}"
					>
						{statusLabel(st)}
					</span>
					</button>
					<!-- solo, shown on hover, and on focus so a keyboard reaches it -->
					<button
						type="button"
						class="absolute right-2 top-1/2 -translate-y-1/2 invisible group-hover:visible group-focus-within:visible rounded-sm border border-[var(--color-border-strong)] bg-[var(--color-surface)] px-1.5 py-0.5 text-[12px] uppercase tracking-wider text-[var(--color-default)] hover:text-[var(--color-bright)]"
						title="show only this radar"
						onclick={() => soloRadar(r.id)}
					>
						solo
					</button>
				</li>
			{/each}
		</ul>

		{#if exportError}
			<!-- Reported rather than thrown. The only thing a reader can do
			     about a canvas that will not export is take an ordinary
			     screenshot, and a button that silently does nothing reads
			     as broken. -->
			<div
				data-export-error
				class="border-t border-[var(--color-warn)]/50 bg-[var(--color-warn)]/10 px-3 py-1 text-[12px] text-[var(--color-warn)]"
			>
				export failed: {exportError}
			</div>
		{/if}
	{/snippet}

	{#snippet sitesBody()}
		<!-- Under its own heading, because the settings menu's last heading
		     is the opacity one and this is not an opacity. -->
		<div
			class="label mt-3 border-t border-[var(--color-border)] pt-3 tracking-[0.2em] text-[var(--color-default)]"
		>
			NEXRAD sites
		</div>
		<button
			data-nexrad-sites
			aria-pressed={nexradSitesOn}
			class="mt-2 flex w-full items-center justify-between rounded-sm border border-[var(--color-border-strong)] px-2 py-1.5 text-left transition-colors hover:bg-[var(--color-elevated)]/40"
			onclick={() => setNexradSites(!nexradSitesOn)}
		>
			<span class="flex items-center gap-2">
				<span
					class="inline-block h-2 w-2 rounded-full {nexradSitesOn
						? 'bg-[var(--color-info)]'
						: 'bg-[var(--color-faint)]'}"
				></span>
				<span class="text-[var(--color-default)]">Show NEXRAD sites</span>
			</span>
			<span class="num text-[12px] {nexradSitesOn ? 'text-[var(--color-info)]' : 'text-[var(--color-faint)]'}">
				{nexradSitesOn ? 'ON' : 'OFF'}
			</span>
		</button>
	{/snippet}

	{#snippet opacityBody()}
		<!-- Opacity, one row per raster layer. The three stack on the same
		     ground, so the question is which to fade against the others.
		     The minimum is 0 rather than the old 10, because a layer you
		     want out of the way entirely is the common case and the toggle
		     for it is elsewhere. -->
		<div
			data-opacity-panel
			class="flex flex-col gap-1"
		>
			{#each OPACITY_LAYERS as key (key)}
				<div class="flex items-center gap-2">
					<span class="w-[4.2rem] shrink-0 text-[12px] uppercase tracking-wider
					             text-[var(--color-muted)]">
						{OPACITY_LABELS[key]}
					</span>
					<input
						type="range"
						min="0"
						max="100"
						step="5"
						data-opacity={key}
						value={opacityPercent(layerOpacity[key])}
						oninput={(e) => {
							layerOpacity = {
								...layerOpacity,
								[key]: opacityFromPercent(
									(e.target as HTMLInputElement).value,
									layerOpacity[key])
							};
						}}
						class="min-w-0 flex-1 accent-[var(--color-ok)]"
						title="{OPACITY_LABELS[key]} opacity"
						aria-label="{OPACITY_LABELS[key]} opacity"
					/>
					<!-- A layer at zero is still switched on and still
					     fetching, so say it is hidden rather than leaving a
					     reader to wonder why it draws nothing.
					     shrink-0 here and min-w-0 on the slider: a range input
					     keeps its ~129px intrinsic width in a flex row, so this
					     label gave way instead and "100%" slid under the thumb. -->
					<span
						class="num w-[2.8rem] shrink-0 text-right text-[12px] {isHidden(layerOpacity[key])
							? 'text-[var(--color-warn)]'
							: 'text-[var(--color-muted)]'}"
					>
						{isHidden(layerOpacity[key])
							? 'hidden'
							: `${opacityPercent(layerOpacity[key])}%`}
					</span>
				</div>
			{/each}
		</div>
	{/snippet}

	<!-- THE DOCK'S CONTENTS, every group expanded, in the order a reader
	     works down them: what is being shown, then what it is made of,
	     then what sits under it, then how hard each layer is painted.
	     Published rather than drawn here. A dock inside the pane would be
	     three docks at three panes and would cover the map in each of
	     them, so the page draws one, beside the panes, and renders the
	     snippet belonging to whichever pane the reader has selected. -->
	{#if inDock}
		<div
			use:portal={'[data-dock-slot]'}
			data-dock-pane={pane}
			class="flex flex-col"
			style="font-size: {scaled(12, uiScale)}px"
		>
			{@render dockSection('Product', compositeBody)}
			{@render dockSection('Radars', radarsBody)}
			<!-- Below the radars, so that it doesn't move the list under the
			     pointer when the first one is ticked. -->
			{#if activeRadars.length > 0}
				{@render dockSection('Moment', momentBody)}
			{/if}
			{@render dockSection('Reference', referenceBody)}
		</div>
		<!-- The opacity sliders go to the toolbar's settings menu, where
		     the console's own preferences live, rather than into the dock
		     beside the product and the radar list. Those get touched
		     constantly and a layer's opacity a few times a session, and
		     the dock had to pin opacity to the bottom to keep the sliders
		     reachable at all on a 950 px window. The pane still owns the
		     values, so this publishes the same snippet to a different
		     host. -->
		<div
			use:portal={'[data-settings-slot]'}
			data-settings-pane={pane}
			style="font-size: {scaled(12, uiScale)}px"
		>
			{@render opacityBody()}
			{#if nexradListed}
				{@render sitesBody()}
			{/if}
		</div>
	{/if}

	<!-- One heading and one rule per group. The groups came from a panel
	     where each drew its own, and three of them drew none. -->
	{#snippet dockSection(name: string, body: import('svelte').Snippet)}
		<!-- flex-col because the rows inside are `justify-between` buttons
		     that were written for the panel's own flex column. In a block
		     each shrank to its text and the ON ran into the layer's name. -->
		<div class="flex flex-col border-b border-[var(--color-border)] last:border-b-0">
			<div
				class="label px-3 pt-2 tracking-[0.2em] text-[var(--color-muted)]"
				style="font-size: {scaled(12, uiScale)}px"
			>{name}</div>
			{@render body()}
		</div>
	{/snippet}
	</div>

</div>
