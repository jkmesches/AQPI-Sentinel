/**
 * National Water Model stream gauge sites.
 *
 * A click on a river site opens its forecast. A site with status `R` shows its
 * observations too, and is drawn larger and with a heavier stroke, because a
 * reader looking for a creek's measured flow needs to see which dots have one
 * before clicking. Where its flow can be compared with the same day in other
 * years, the dot has the color of its class (see `flowClass.ts`).
 *
 * The flow changes by the hour, so the list is fetched again while the layer is
 * on. The new list goes into the source that is on the map, since a layer that
 * is taken off and added again blinks.
 */
import type { ExpressionSpecification } from 'maplibre-gl';

import { PALETTE } from '../../palette';
import {
	dotEdge, FLOW_CLASSES, flowClassOf, isCurrent, rankText, type FlowRank
} from '../flowClass';
import { gaugeKey } from '../gaugeHover';
import type { GaugeProps } from '../gaugePopup';
import type { LayerCtx, LayerModule, MapLike, Theme } from './registry';

export const GAUGE_SOURCE = 'stream-gauges';
export const GAUGE_LAYER = 'stream-gauge-marker';
export const GAUGE_LABEL = 'stream-gauge-label';

/** Where the backend proxies the site list. */
export const GAUGES_URL = '/api/upstream/stream_gauges';

/** The status that marks a site whose observations are fetched. */
export const LIVE_STATUS = 'R';

/** How old the list gets before it is fetched again. */
export const REFRESH_MS = 5 * 60_000;
const FETCH_TIMEOUT_MS = 30_000;

/** A gauge with observations that has no class. Gray, since the blues mean high water. */
const LIVE_FILL = '#808880';
const BASIC_FILL = { light: '#45708f', dark: '#6e8aa0' };
const LABEL = { light: '#083f60', dark: '#b5dcec' };
const STROKE = { light: PALETTE.light.canvas, dark: PALETTE.dark.canvas };

/** One site, as the backend reports it. */
export interface GaugeSite extends FlowRank {
	comid: string;
	lat: number;
	lon: number;
	status: string;
	/** The location's common name, empty where the list has none. */
	name?: string;
	/** The USGS site number, empty where the list has none. */
	site_no?: string;
	/** What it measures: river, canal, reservoir, or release. */
	kind?: string;
	/** Whether the tide turns the flow around. */
	tidal?: boolean;
}

/** The site list, and when it was fetched. */
interface GaugeList {
	sites: readonly GaugeSite[];
	at: number;
}

/**
 * Turn the backend's site list into point features.
 *
 * The properties hold what the popup and the paint read, and no more, to keep
 * a feature collection of 468 points cheap to hand to MapLibre.
 *
 * @param sites The site list.
 * @param seenAt When it was fetched, in milliseconds since the epoch.
 * @param now The current time. The classes of a list over an hour old are left out.
 * @returns A FeatureCollection ready for a GeoJSON source.
 */
export function gaugesToGeo(
	sites: readonly GaugeSite[],
	seenAt: number = Date.now(),
	now: number = seenAt
): GeoJSON.FeatureCollection {
	const current = isCurrent(seenAt, now);
	return {
		type: 'FeatureCollection',
		features: sites.map((s) => {
			const flowClass = (current && flowClassOf(s.flow_class)?.id) || '';
			return {
				type: 'Feature' as const,
				properties: {
					comid: s.comid, status: s.status, name: s.name ?? '', siteNo: s.site_no ?? '',
					kind: s.kind ?? '', tidal: s.tidal ?? false,
					flowClass, rank: flowClass && rankText(s), seenAt
				},
				geometry: { type: 'Point' as const, coordinates: [s.lon, s.lat] }
			};
		})
	};
}

/** Tell whether an entry of the list can be drawn. */
function isSite(entry: unknown): entry is GaugeSite {
	const s = entry as Partial<GaugeSite> | null;
	return typeof s === 'object' && s !== null && typeof s.comid === 'string'
		&& Number.isFinite(s.lat) && Number.isFinite(s.lon);
}

/**
 * Fetch the site list.
 *
 * @param fetcher The fetch to use.
 * @returns The sites that can be drawn.
 * @raises Error If the upstream answers with a non-OK status, or with something
 *     that isn't a list of gauges. An empty layer would look like a region
 *     without gauges.
 */
export async function loadStreamGauges(fetcher: typeof fetch = fetch): Promise<GaugeSite[]> {
	const r = await fetcher(GAUGES_URL, { signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) });
	if (!r.ok) throw new Error(`${GAUGES_URL} returned HTTP ${r.status}`);
	const body = (await r.json()) as { sites?: unknown } | null;
	const sites = Array.isArray(body?.sites) ? body.sites.filter(isSite) : [];
	if (sites.length === 0) throw new Error(`${GAUGES_URL} returned no gauges`);
	return sites;
}

const pick = (table: Record<Theme, string>, t: Theme) => table[t];

/** Whether a feature is a site with observations, as a style expression. */
const isLive: ExpressionSpecification = ['==', ['get', 'status'], LIVE_STATUS];

/**
 * Choose a paint value by class, and by whether there are observations.
 *
 * @param ranked The value of each class, in the order of `FLOW_CLASSES`.
 * @param live The value of a gauge with observations and no class.
 * @param basic The value of a gauge without observations.
 * @returns A style expression.
 */
function byClass<T extends number | string>(
	ranked: readonly T[], live: T, basic: T
): ExpressionSpecification {
	const cases = FLOW_CLASSES.flatMap((c, i) => [c.id, ranked[i]]);
	return ['match', ['get', 'flowClass'], ...cases,
		['case', isLive, live, basic]] as unknown as ExpressionSpecification;
}

/** A source whose data can be replaced in place. */
interface DataSource {
	setData(data: GeoJSON.FeatureCollection): unknown;
}

const holdsData = (source: unknown): source is DataSource =>
	typeof (source as Partial<DataSource> | null | undefined)?.setData === 'function';

/** The overlay, with a way to bring what it shows up to date. */
export interface GaugeLayer extends LayerModule {
	/**
	 * Fetch the list again if it is over 5 minutes old, and show it.
	 *
	 * Does nothing while the layer is off. When the fetch fails, the last list
	 * stays, and its colors go after an hour.
	 *
	 * @param map The map.
	 * @param alive Whether the map can still be drawn on. Asked again after the fetch.
	 */
	refresh(map: MapLike, alive: () => boolean): Promise<void>;
	/**
	 * Bring a gauge from an older list, such as the search box's, up to date.
	 *
	 * @param gauge The gauge.
	 * @returns What the map shows of it, or the gauge as given while the layer has no list.
	 */
	newest(gauge: LiveGauge): LiveGauge;
}

/** A gauge as a feature's properties carry it. */
export type LiveGauge = GaugeProps & { status: string };

/** What the overlay can be given. */
export interface GaugeLayerOptions {
	/** The clock, in milliseconds since the epoch. */
	now?: () => number;
	/** Told whether any gauge on the map has a class, each time the list is shown. */
	onShown?: (ranked: boolean) => void;
}

/**
 * The stream-gauge overlay.
 *
 * @param fetcher The fetch to use. Overridable for tests.
 * @param options The clock, and who to tell about the classes.
 * @returns A module the registry can apply.
 */
export function streamGaugesLayer(
	fetcher: typeof fetch = fetch,
	{ now = Date.now, onShown }: GaugeLayerOptions = {}
): GaugeLayer {
	let list: GaugeList | null = null;
	let triedAt = -Infinity;

	const load = async (): Promise<GaugeList> => {
		triedAt = now();
		return { sites: await loadStreamGauges(fetcher), at: now() };
	};
	const features = ({ sites, at }: GaugeList): GeoJSON.FeatureCollection => {
		const geo = gaugesToGeo(sites, at, now());
		onShown?.(geo.features.some((f) => f.properties?.flowClass));
		return geo;
	};
	const redraw = (map: MapLike, alive: () => boolean): void => {
		const source = alive() ? map.getSource(GAUGE_SOURCE) : null;
		if (list && holdsData(source)) source.setData(features(list));
	};
	const refresh = async (map: MapLike, alive: () => boolean): Promise<void> => {
		// `load` sets the time before it waits, so two fetches never overlap. The
		// computer's clock can also be set back.
		const due = Math.abs(now() - triedAt) >= REFRESH_MS;
		if (!list || !due || !alive() || !map.getSource(GAUGE_SOURCE)) return;
		// A tab that comes back after hours loses its old colors before it waits.
		if (!isCurrent(list.at, now())) redraw(map, alive);
		try {
			list = await load();
		} catch (e) {
			console.warn('stream gauges: the list could not be refreshed', e);
		}
		redraw(map, alive);
	};
	const newest = (gauge: LiveGauge): LiveGauge => {
		const site = list?.sites.find((s) => (s.site_no || s.comid) === gaugeKey(gauge));
		if (!list || !site) return gauge;
		return gaugesToGeo([site], list.at, now()).features[0].properties as LiveGauge;
	};

	return {
		id: 'streamGauges',
		layers: [GAUGE_LABEL, GAUGE_LAYER],
		sources: [GAUGE_SOURCE],
		refresh,
		newest,
		async build(ctx: LayerCtx): Promise<void> {
			// An upstream that is unreachable leaves the toggle on and the
			// layer absent, so the next pass tries again. The registry
			// records the error either way.
			list ??= await load();
			// `isStyleLoaded()` is deliberately not checked here: it flickers
			// false whenever any other source is processing tiles, which on
			// this map means every time the watershed GeoJSON finishes
			// parsing, and it would race our own additions.
			if (!ctx.alive() || ctx.map.getSource(GAUGE_SOURCE)) return;
			const edges = FLOW_CLASSES.map((c) => dotEdge(c, ctx.theme));
			ctx.map.addSource(GAUGE_SOURCE, { type: 'geojson', data: features(list) });
			ctx.map.addLayer(
				{
					id: GAUGE_LAYER,
					type: 'circle',
					source: GAUGE_SOURCE,
					layout: {
						// The outer classes are drawn over the others, and a gauge
						// with observations over one without.
						'circle-sort-key': byClass(FLOW_CLASSES.map((c) => (c.ring ? 3 : 2)), 1, 0)
					},
					paint: {
						'circle-radius': byClass(FLOW_CLASSES.map((c) => c.radius), 4.5, 3),
						'circle-color': byClass(FLOW_CLASSES.map((c) => c.color),
							LIVE_FILL, pick(BASIC_FILL, ctx.theme)),
						'circle-opacity': ['case', isLive, 0.95, 0.6],
						'circle-stroke-color': byClass(edges.map((e) => e.color),
							pick(STROKE, ctx.theme), pick(STROKE, ctx.theme)),
						'circle-stroke-width': byClass(edges.map((e) => e.width), 1.2, 0.6)
					}
				},
				ctx.before(GAUGE_LAYER)
			);
			ctx.map.addLayer(
				{
					id: GAUGE_LABEL,
					type: 'symbol',
					source: GAUGE_SOURCE,
					minzoom: 11,
					layout: {
						'symbol-sort-key': ['case', isLive, 0, 1],
						'text-field': ['get', 'name'],
						'text-size': 12,
						'text-max-width': 11,
						'text-variable-anchor': ['left', 'right', 'top', 'bottom'],
						'text-radial-offset': 0.8,
						'text-justify': 'auto',
						'text-font': ['Stadia Regular']
					},
					paint: {
						'text-color': pick(LABEL, ctx.theme),
						'text-halo-color': pick(STROKE, ctx.theme),
						'text-halo-width': 1.3
					}
				},
				ctx.before(GAUGE_LABEL)
			);
			// A layer that was off for a while comes back with its old list first.
			void refresh(ctx.map, ctx.alive);
		}
	};
}
