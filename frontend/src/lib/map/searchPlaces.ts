/**
 * What the map's search box can find, apart from the radars.
 *
 * Each dataset becomes a list of entries for `search.ts`. A profile searches
 * only the overlays it carries, so a Southern California map never flies to a
 * Northern California dam.
 */
import { BURN_SCAR_YEARS_MAX } from '$lib/mapPrefs';
import { ALARM_DATE, burnScarWindow } from './burnScars';
import { cameraSite, hasVideo } from './cameras';
import { svgEsc } from './gaugeChart';
import { DAMS_URL, WATERSHEDS_URL } from './layers/geography';
import { burnScarUrl } from './layers/burnScars';
import { camerasUrl } from './layers/cameras';
import { GAUGES_URL, gaugesToGeo, type GaugeSite } from './layers/streamGauges';
import { boundsCenter, coordinateBounds, type Bounds, type SearchEntry } from './search';

/** The named rivers, one point each. Much smaller than the lines. */
export const RIVER_NAMES_URL = '/data/river-names-norcal.json';

/** The named lakes, ponds, reservoirs, lagoons, and bays, one point each. */
export const LAKES_URL = '/data/lakes-norcal.json';

/** What the lake list may call an entry. */
const LAKE_KINDS: readonly string[] = ['lake', 'pond', 'reservoir', 'lagoon', 'bay'];

/** The zooms for a place without an outline. A bay is larger than a pond. */
const BAY_ZOOM = 11;
const LAKE_ZOOM = 13;

type Props = Record<string, unknown>;

const text = (value: unknown): string => (typeof value === 'string' ? value : '');

/** An area in words, with a decimal below 10 acres, where many ponds are. */
function acresText(acres: unknown): string {
	if (typeof acres !== 'number') return '';
	if (acres < 0.1) return 'under 0.1 acres';
	const shown = acres < 10 ? Math.round(acres * 10) / 10 : Math.round(acres);
	return `${shown.toLocaleString('en-US')} ${shown === 1 ? 'acre' : 'acres'}`;
}

/**
 * A dam's name as the search box lists it.
 *
 * The inventory leaves "Dam" off most names, and some are then the lake's. Donner
 * Lake is in the lake list too, so the box would show it twice.
 */
function damName(name: string): string {
	return /\b(dam|dike|weir)s?\b/i.test(name) ? name : `${name} Dam`;
}

/** A point feature's position, or null for another shape. */
function pointOf(feature: GeoJSON.Feature): { lng: number; lat: number } | null {
	if (feature.geometry?.type !== 'Point') return null;
	const [lng, lat] = feature.geometry.coordinates;
	return { lng, lat };
}

/**
 * List the dams, which can also be found by their other names, such as the lake's.
 *
 * @param dams The dam list.
 * @returns One entry per dam.
 */
export function damPlaces(dams: GeoJSON.FeatureCollection): SearchEntry[] {
	return dams.features.flatMap((f, i) => {
		const at = pointOf(f);
		const p: Props = f.properties ?? {};
		const name = text(p.name);
		if (!at || !name) return [];
		const also = text(p.also);
		return [{
			id: `dam-${i}`, name: damName(name), kind: 'dam', ...at,
			aliases: also.split(',').filter((other) => other.trim()),
			detail: also || text(p.river) || undefined, zoom: 12, overlay: 'reservoirs', props: p
		}];
	});
}

/**
 * List the named rivers, larger ones first among those with one name.
 *
 * @param rivers The river names, each with its bounds, its watershed, and the
 *     river it flows into.
 * @returns One entry per river.
 */
export function riverPlaces(rivers: GeoJSON.FeatureCollection): SearchEntry[] {
	return rivers.features.flatMap((f, i) => {
		const at = pointOf(f);
		const p: Props = f.properties ?? {};
		const name = text(p.name);
		if (!at || !name) return [];
		const basin = text(p.basin);
		const into = text(p.into);
		return [{
			id: `river-${i}`, name, kind: 'river', ...at, overlay: 'rivers',
			detail: [into && `into ${into}`, basin && `${basin} watershed`]
				.filter(Boolean).join(', ') || undefined,
			bounds: Array.isArray(p.bounds) ? p.bounds as Bounds : undefined
		}];
	});
}

/**
 * List the lakes and the like, larger ones first among those with one name.
 *
 * No overlay goes with them, since the basemap draws the water.
 *
 * @param lakes The lake list, each with its kind and its watershed, and with its
 *     bounds and its area where those are known.
 * @returns One entry per lake.
 */
export function lakePlaces(lakes: GeoJSON.FeatureCollection): SearchEntry[] {
	return lakes.features.flatMap((f, i) => {
		const at = pointOf(f);
		const p: Props = f.properties ?? {};
		const name = text(p.name);
		const kind = text(p.kind);
		if (!at || !name || !LAKE_KINDS.includes(kind)) return [];
		const basin = text(p.basin);
		const formerly = text(p.formerly);
		return [{
			id: `lake-${i}`, name, kind, ...at, aliases: formerly ? [formerly] : [],
			detail: [formerly && `formerly ${formerly}`, basin && `${basin} watershed`,
				acresText(p.acres)].filter(Boolean).join(', ') || undefined,
			bounds: Array.isArray(p.bounds) ? p.bounds as Bounds : undefined,
			zoom: kind === 'bay' ? BAY_ZOOM : LAKE_ZOOM
		}];
	});
}

/**
 * List the watersheds.
 *
 * @param watersheds The outlines.
 * @returns One entry per watershed.
 */
export function watershedPlaces(watersheds: GeoJSON.FeatureCollection): SearchEntry[] {
	return watersheds.features.flatMap((f) => {
		const p: Props = f.properties ?? {};
		const bounds = coordinateBounds((f.geometry as { coordinates?: unknown })?.coordinates);
		const name = text(p.NAME);
		if (!name || !bounds) return [];
		const huc = text(p.HUC8);
		return [{
			id: `huc-${huc || name}`, name, kind: 'watershed', ...boundsCenter(bounds),
			aliases: huc ? [huc] : [], detail: huc ? `HUC-8 ${huc}` : undefined,
			bounds, overlay: 'watersheds'
		}];
	});
}

/**
 * List the stream gauges, which can also be found by USGS number or COMID.
 *
 * @param sites The gauge list.
 * @returns One entry per gauge.
 */
export function gaugePlaces(sites: readonly GaugeSite[]): SearchEntry[] {
	return gaugesToGeo(sites).features.flatMap((f) => {
		const at = pointOf(f);
		if (!at) return [];
		const p = f.properties as Record<string, string>;
		return [{
			id: `gauge-${p.siteNo || p.comid}`, name: p.name || `COMID ${p.comid}`,
			kind: 'gauge', ...at, aliases: [p.siteNo, p.comid].filter(Boolean),
			detail: p.siteNo ? `USGS ${p.siteNo}` : undefined,
			zoom: 13, overlay: 'streamGauges', props: p
		}];
	});
}

/**
 * The ways people write a road's number, by how a camera's place writes it.
 *
 * Each has only the names of its own class, or "US 12" would find SR 121.
 */
const STATE_ROUTE = ['SR', 'State Route', 'CA', 'Highway', 'Hwy', 'Route'];
const ROAD_WORDS: Readonly<Record<string, readonly string[]>> = {
	US: ['US', 'Highway', 'Hwy', 'Route'],
	SR: STATE_ROUTE,
	// The signs on SR 37 say "Highway".
	Highway: STATE_ROUTE,
	I: ['I', 'Interstate', 'Highway', 'Hwy', 'Freeway']
};

/** Write out the numbered roads in a text in each way, with and without a space. */
function roadNames(place: string): string[] {
	return [...place.matchAll(/\b(US|SR|I|Highway)[ -](\d+)\b/g)].flatMap(([, road, n]) =>
		ROAD_WORDS[road].flatMap((word) => [`${word} ${n}`, `${word}${n}`]));
}

/**
 * List the places with a camera.
 *
 * They can also be found by the cameras' ids, the towns and roads nearby, the
 * owner, and the words for a camera.
 *
 * @param cameras The camera list.
 * @returns One entry per place.
 */
export function cameraPlaces(cameras: GeoJSON.FeatureCollection): SearchEntry[] {
	return cameras.features.flatMap((f, i) => {
		const at = pointOf(f);
		const site = cameraSite(f.properties);
		if (!at || !site.name) return [];
		const near = text(f.properties?.near).split(',').map((n) => n.trim()).filter(Boolean);
		return [{
			id: `camera-${i}`, name: site.name, kind: 'camera', ...at,
			aliases: site.views.map((view) => view.id),
			hints: [...near, ...roadNames(`${site.name}, ${near.join(', ')}`), site.owner,
				...(hasVideo(site) ? ['video'] : [])],
			phrases: ['cameras', 'webcams', 'cctv', 'live feeds', 'live cameras', 'traffic cameras',
				'traffic cams', ...(hasVideo(site) ? ['live video'] : [])],
			detail: [near[0], site.owner].filter(Boolean).join(' · ') || undefined,
			zoom: 13, overlay: 'cameras', props: f.properties ?? {}
		}];
	});
}

/**
 * List the burn scars by the name of the fire.
 *
 * The file goes back further than the slider, so a fire the map can't draw is
 * left out.
 *
 * @param scars The fire perimeters, whose names are in capitals.
 * @param now Milliseconds since the epoch. Injectable for tests.
 * @returns One entry per fire.
 */
export function firePlaces(
	scars: GeoJSON.FeatureCollection, now: number = Date.now()
): SearchEntry[] {
	return scars.features.flatMap((f, i) => {
		const p: Props = f.properties ?? {};
		const alarm = p[ALARM_DATE];
		if (typeof alarm !== 'number' || burnScarWindow(alarm, now) > BURN_SCAR_YEARS_MAX) return [];
		const bounds = coordinateBounds((f.geometry as { coordinates?: unknown })?.coordinates);
		const fire = text(p.FIRE_NAME).toLowerCase().replace(/(^|[^a-z'])[a-z]/g,
			(start) => start.toUpperCase());
		if (!fire || !bounds) return [];
		return [{
			id: `fire-${i}`, name: `${fire} Fire`, kind: 'burn scar', ...boundsCenter(bounds),
			detail: [p.YEAR_ && String(p.YEAR_), acresText(p.GIS_ACRES)].filter(Boolean).join(', ')
				|| undefined,
			bounds, overlay: 'burnScars', props: p
		}];
	});
}

/**
 * Write a list in words, such as "radars, rivers, and dams".
 *
 * @param items What to list.
 * @returns The text, empty for an empty list.
 */
export function listOf(items: readonly string[]): string {
	if (items.length < 3) return items.join(' and ');
	return `${items.slice(0, -1).join(', ')}, and ${items[items.length - 1]}`;
}

/**
 * Lay out the popup of a place that has only a name, such as a river or a lake.
 *
 * @param entry The place.
 * @returns Markup for a MapLibre popup.
 */
export function placePopupHtml(entry: SearchEntry): string {
	const note = entry.detail ?? entry.kind;
	return `<div class="gauge-popup"><div class="gauge-title">${svgEsc(entry.name)}</div>`
		+ `<div class="gauge-muted">${svgEsc(note)}</div></div>`;
}

/** The lists `loadPlaces` read, and the ones it couldn't. */
export interface PlacesResult {
	places: SearchEntry[];
	/** The kinds whose file couldn't be read, so the box can say so. */
	missing: string[];
}

/**
 * Load each dataset this deployment has into search entries.
 *
 * A file that can't be read costs its own entries and no others.
 *
 * @param overlays The profile's overlays.
 * @param profile The profile's slug, which names its burn scar file.
 * @param fetcher The fetch to use. Overridable for tests.
 * @param only The kinds to read, as `missing` names them. All of them if absent.
 * @returns The entries, and the kinds that are missing.
 */
export async function loadPlaces(
	overlays: readonly string[],
	profile: string,
	fetcher: typeof fetch = fetch,
	only?: readonly string[]
): Promise<PlacesResult> {
	const collection = (read: (data: GeoJSON.FeatureCollection) => SearchEntry[]) =>
		(body: unknown) => read(body as GeoJSON.FeatureCollection);
	const sources: [string, string, string, (body: unknown) => SearchEntry[]][] = [
		['rivers', 'rivers', RIVER_NAMES_URL, collection(riverPlaces)],
		['rivers', 'lakes', LAKES_URL, collection(lakePlaces)],
		['reservoirs', 'dams', DAMS_URL, collection(damPlaces)],
		['stream_gauges', 'gauges', GAUGES_URL,
			(body) => gaugePlaces((body as { sites: GaugeSite[] }).sites)],
		['watersheds', 'watersheds', WATERSHEDS_URL, collection(watershedPlaces)],
		['burn_scars', 'burn scars', burnScarUrl(profile), collection(firePlaces)],
		['cameras', 'cameras', camerasUrl(profile), collection(cameraPlaces)]
	];
	const missing: string[] = [];
	const lists = await Promise.all(sources
		.filter(([overlay, kind]) => overlays.includes(overlay) && (only?.includes(kind) ?? true))
		.map(async ([, kind, url, read]) => {
			try {
				const reply = await fetcher(url);
				if (!reply.ok) throw new Error(`${url} returned HTTP ${reply.status}`);
				return read(await reply.json());
			} catch (e) {
				console.warn('search: could not read', url, e);
				missing.push(kind);
				return [];
			}
		}));
	return { places: lists.flat(), missing };
}

/** How long after a list fails before it is asked for again. */
export const RETRY_MS = 30_000;

/**
 * The lists the search box has read so far.
 *
 * The box asks on each keystroke, and this decides when that fetches anything.
 */
export class PlaceLists {
	places: SearchEntry[] = [];
	/** The kinds whose file couldn't be read. */
	missing: string[] = [];
	#busy = false;
	#retryAt = 0;

	/**
	 * Tell whether a load would fetch anything now.
	 *
	 * @param now Milliseconds since the epoch. Injectable for tests.
	 * @returns True before the first load, and again some time after a list failed.
	 */
	due(now: number = Date.now()): boolean {
		return !this.#busy && now >= this.#retryAt;
	}

	/**
	 * Read all the lists the first time, and then only the ones that failed.
	 *
	 * @param overlays The profile's overlays.
	 * @param profile The profile's slug.
	 * @param fetcher The fetch to use. Overridable for tests.
	 * @param clock Gives milliseconds since the epoch. Overridable for tests.
	 */
	async load(
		overlays: readonly string[],
		profile: string,
		fetcher: typeof fetch = fetch,
		clock: () => number = Date.now
	): Promise<void> {
		if (!this.due(clock())) return;
		this.#busy = true;
		const only = this.missing.length > 0 ? this.missing : undefined;
		const { places, missing } = await loadPlaces(overlays, profile, fetcher, only);
		this.places = [...this.places, ...places];
		this.missing = missing;
		this.#retryAt = missing.length > 0 ? clock() + RETRY_MS : Infinity;
		this.#busy = false;
	}
}
