/**
 * What this deployment is: its name, its data source, where its map opens and
 * which products it can place.
 *
 * The Bay Area centre and zoom were hard-coded in both map components, so an
 * XQPI instance — watching one radar in Pasadena, 375 km outside both AQPI
 * map extents — opened on an empty stretch of Northern California with its
 * only radar off-screen.
 *
 * The backend knows which network it is serving; the frontend did not. So the
 * profile supplies a home view over /api/version and the components fall back
 * to their own tuned constants when it does not. Deliberately NOT derived from
 * the radar list: fitting AQPI's nine radars plus their range rings centres
 * near 38.5N 121.9W, because the three NEXRAD rings (100 km when this was
 * measured, 200 km since 2026-11-23) drag it ~85 km or more north-east of
 * the view AQPI has always opened at. Deriving would have been
 * self-maintaining and would also have moved a live deployment's startup
 * view as a side effect of adding a second profile.
 */

/**
 * Regional map furniture. The first four are Northern California datasets,
 * shared by every AQPI deployment, and `reservoirs` is the dam list.
 * `burn_scars` and `cameras` have a file per profile, such as
 * `burn-scars-<profile>.json`, so a deployment offers them only when its own
 * file has been generated.
 */
export const ALL_OVERLAYS = [
	'watersheds', 'rivers', 'reservoirs', 'stream_gauges', 'burn_scars', 'cameras'
] as const;
export type Overlay = (typeof ALL_OVERLAYS)[number];

/** Radar id to moment label to the prefix the published tree uses. */
export type MomentPrefixes =
	Readonly<Record<string, Readonly<Record<string, string>>>>;

/** Product id to the units it publishes and what the mount held for each. */
export type UnitTable = Readonly<Record<string, {
	units: readonly string[];
	state: Readonly<Record<string, string>>;
}>>;

/**
 * Profile slugs are interpolated into a static asset path, so the shape is
 * constrained here rather than trusted. Anything with a slash, a dot or a
 * percent escape is rejected.
 *
 * A rejected or absent profile becomes the empty string rather than `aqpi`,
 * which is the opposite of how the rest of this module falls back. The
 * difference is that the other fallbacks are cosmetic, while this one picks a
 * geographic dataset: defaulting an XQPI deployment to `aqpi` would draw
 * Northern California fire perimeters 375 km off the map it is watching, and
 * they would look exactly as authoritative as the right ones. An empty
 * profile draws nothing, which is the honest answer when the backend did not
 * say which network this is.
 */
const PROFILE_RE = /^[a-z0-9_-]{1,32}$/;
const PROFILE_UNKNOWN = '';

/** Geographic bounds for a raster overlay, in the shape MapView already uses. */
export interface Extent {
	west: number;
	east: number;
	south: number;
	north: number;
}

export interface Product {
	id: string;
	label: string;
}

export interface SiteMap {
	/**
	 * Which radar network this instance watches, e.g. "aqpi" or "xqpi".
	 * Names the per-profile overlay assets, so it is validated against
	 * PROFILE_RE before it reaches a URL. Empty means the backend did not
	 * say, and a caller must draw no per-profile data rather than guess.
	 */
	profile: string;
	/** What this deployment calls itself, e.g. "AQPI Sentinel". */
	name: string;
	/** The data source, for an exported map's credit and the phone's About line. */
	dataSource: string;
	/** Whether this deployment reads products and radars from radarca. */
	hasRadarca: boolean;
	/** Whether radar-display's elevations can be offered on the map. */
	hasRadarDisplay: boolean;
	/** Whether frames come off a mount, so the map may load a whole loop ahead. */
	hasMount: boolean;
	/** Whether servers push their vitals here, which the Servers page shows. */
	hasServers: boolean;
	/**
	 * The products this deployment publishes, when its ids are not the ones
	 * the map's own picker table knows. Null keeps that table.
	 */
	products: Product[] | null;
	/**
	 * Which product the LB3 participation rows are about, e.g. "comp_ref" on
	 * AQPI and "composite_ref" on XQPI. The Products rail reports a short
	 * composite on that row, named with the radars it is missing, rather than
	 * reddening radars that are arriving on time.
	 *
	 * Empty means the backend did not say, and the rail shows no such row. A
	 * guess would attach a composite's fault to whatever product happened to
	 * match, which is worse than leaving the reading on the radar rail alone.
	 */
	compositeProduct: string;
	home: HomeView;
	/** Which overlay toggles to offer. Empty means offer none. */
	overlays: readonly Overlay[];
	/**
	 * One box applied to every composite this deployment publishes, replacing
	 * the per-product table. Null keeps that table, which is AQPI's.
	 */
	compExtent: Record<string, Extent> | null;
	/**
	 * Which of those extents are assumed rather than sourced, by product id.
	 * A placed overlay is pixel-for-pixel as convincing as a surveyed one, so
	 * the map says which is which rather than letting them look alike.
	 */
	compExtentProvisional: readonly string[];
	/**
	 * Radar id to moment label to the prefix the published tree uses, as the
	 * backend's own `moment_to_prefix()` resolves it.
	 *
	 * The moment picker is built from this rather than from a constant. AQPI
	 * writes "Differential Reflectivity" where XQPI writes
	 * "DifferentialReflectivity", AQPI has a RhoHV that XQPI does not, and
	 * the C-band's PhiDP resolves differently from the X-bands'. A constant
	 * carrying one profile's spelling sent three labels the other profile's
	 * scan route answers 400 to.
	 *
	 * Null means the backend did not say, and the picker falls back to its
	 * own list.
	 */
	momentPrefixes: MomentPrefixes | null;
	/**
	 * Product id to the units it can be shown in, canonical first, and
	 * where each one comes from. $lib/map/units reads the states.
	 *
	 * Only products with a real second unit appear.
	 *
	 * Null means the backend did not say, and no unit control is offered.
	 */
	productUnits: UnitTable | null;
}

export interface HomeView {
	/** [lon, lat] — MapLibre's order, not lat/lon. */
	center: [number, number];
	zoom: number;
}

const FALLBACK_NAME = 'AQPI Sentinel';
// Empty, because a source line is a claim about where the bytes came from and
// nothing here can check it. The old default named radarca on every
// deployment, including AQPI, which reads almost everything off its mount, and
// XQPI, which never contacts radarca at all. A blank credit says nothing;
// the wrong hostname says something false.
const FALLBACK_SOURCE = '';

function looksLikeExtent(v: unknown): v is Extent {
	if (!v || typeof v !== 'object') return false;
	const e = v as Extent;
	return (
		[e.west, e.east, e.south, e.north].every((n) => Number.isFinite(n)) &&
		// A reversed or zero-area box renders as an invisible or mirrored
		// overlay rather than erroring, so reject it here.
		e.west < e.east && e.south < e.north &&
		Math.abs(e.west) <= 180 && Math.abs(e.east) <= 180 &&
		Math.abs(e.south) <= 90 && Math.abs(e.north) <= 90
	);
}

/**
 * Validate the moment table, dropping whatever does not parse.
 *
 * A bad entry costs that radar or that moment its picker button rather than
 * the whole table, which matches how the extents are handled above.
 *
 * @param v The `moment_prefixes` field, unvalidated.
 * @returns The table, or null when nothing usable came back.
 */
function parseMomentPrefixes(v: unknown): MomentPrefixes | null {
	if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
	const out: Record<string, Record<string, string>> = {};
	for (const [radar, moments] of Object.entries(v as Record<string, unknown>)) {
		if (!moments || typeof moments !== 'object' || Array.isArray(moments)) {
			continue;
		}
		const inner: Record<string, string> = {};
		for (const [label, prefix] of
			Object.entries(moments as Record<string, unknown>)) {
			if (typeof prefix === 'string' && prefix) inner[label] = prefix;
		}
		if (Object.keys(inner).length > 0) out[radar] = inner;
	}
	return Object.keys(out).length > 0 ? out : null;
}

/**
 * Validate the unit table, dropping whatever does not parse.
 *
 * A product whose entry is malformed loses its unit control rather than
 * taking the whole table down, which matches how the extents are handled.
 *
 * @param v The `product_units` field, unvalidated.
 * @returns The table, or null when nothing usable came back.
 */
function parseUnitTable(v: unknown): UnitTable | null {
	if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
	const out: Record<string, {
		units: string[]; state: Record<string, string>;
	}> = {};
	for (const [pid, entry] of Object.entries(v as Record<string, unknown>)) {
		if (!entry || typeof entry !== 'object') continue;
		const e = entry as { units?: unknown; state?: unknown };
		if (!Array.isArray(e.units)) continue;
		const units = e.units.filter((u): u is string => typeof u === 'string');
		if (units.length < 2) continue;
		const state: Record<string, string> = {};
		if (e.state && typeof e.state === 'object' && !Array.isArray(e.state)) {
			for (const [k, val] of
				Object.entries(e.state as Record<string, unknown>)) {
				if (typeof val === 'string') state[k] = val;
			}
		}
		out[pid] = { units, state };
	}
	return Object.keys(out).length > 0 ? out : null;
}

function parseExtents(v: unknown): Record<string, Extent> | null {
	if (!v || typeof v !== 'object' || Array.isArray(v)) return null;
	const out: Record<string, Extent> = {};
	for (const [k, ext] of Object.entries(v as Record<string, unknown>)) {
		if (looksLikeExtent(ext)) out[k] = ext;
	}
	return Object.keys(out).length ? out : null;
}

function looksLikeHomeView(v: unknown): v is HomeView {
	if (!v || typeof v !== 'object') return false;
	const c = (v as HomeView).center;
	const z = (v as HomeView).zoom;
	return (
		Array.isArray(c) &&
		c.length === 2 &&
		// Reject a lat/lon swap rather than opening the map in the Indian
		// Ocean: no inhabited radar site has |lat| > 90, and a swapped pair
		// puts a longitude there.
		Number.isFinite(c[0]) && Math.abs(c[0]) <= 180 &&
		Number.isFinite(c[1]) && Math.abs(c[1]) <= 90 &&
		Number.isFinite(z) && z >= 0 && z <= 22
	);
}

/**
 * Resolve the home view, falling back to `fallback` on anything unexpected.
 *
 * Never throws and never returns a partial view: the map is constructed from
 * the result, so a failed fetch or a malformed payload must degrade to the
 * built-in view rather than leaving the map without a camera. A profile that
 * supplies no home view (every AQPI deployment) also lands on the fallback,
 * which is why that path is the common one rather than the error one.
 */
let _cached: Promise<SiteMap> | null = null;

/**
 * The deployment's identity and map configuration, fetched once.
 *
 * Memoised because four call sites want it — the navbar, the page title, the
 * desktop map and the mobile map — and they must not each issue a request.
 * The result never changes for the life of the page: a profile switch means a
 * restart.
 */
export function getSite(fallback: HomeView = { center: [-122.6, 37.95], zoom: 7.2 }): Promise<SiteMap> {
	if (!_cached) _cached = resolveHomeView(fallback);
	return _cached;
}

export async function resolveHomeView(
	fallback: HomeView,
	fetcher: typeof fetch = fetch,
	url = '/api/version'
): Promise<SiteMap> {
	const miss: SiteMap = {
		profile: PROFILE_UNKNOWN,
		name: FALLBACK_NAME, dataSource: FALLBACK_SOURCE, hasRadarca: true,
		hasRadarDisplay: true, hasMount: false, hasServers: false,
		products: null, compositeProduct: '', home: fallback, overlays: ALL_OVERLAYS,
		compExtent: null, compExtentProvisional: [], momentPrefixes: null,
		productUnits: null
	};
	try {
		const resp = await fetcher(url);
		if (!resp.ok) return miss;
		const body = await resp.json();
		const hv = body?.home_view;
		const ov = body?.map_overlays;
		return {
			// An old backend that predates the field, or a hand-edited one,
			// yields the empty string rather than a guess at which network
			// this is. See PROFILE_UNKNOWN.
			profile: typeof body?.profile === 'string' && PROFILE_RE.test(body.profile)
				? body.profile : PROFILE_UNKNOWN,
			home: looksLikeHomeView(hv)
				? { center: [hv.center[0], hv.center[1]], zoom: hv.zoom }
				: fallback,
			// An absent key means an older backend that predates the field, so
			// keep every overlay — the AQPI behaviour. An empty ARRAY is a
			// profile saying it has none, and must be honoured.
			overlays: Array.isArray(ov)
				? ov.filter((o): o is Overlay => (ALL_OVERLAYS as readonly string[]).includes(o))
				: ALL_OVERLAYS,
			// Per product id. Anything that does not parse as a usable box is
			// dropped, so a bad entry costs that one product its overlay
			// rather than the whole table.
			compExtent: parseExtents(body?.comp_extent),
			compExtentProvisional: Array.isArray(body?.comp_extent_provisional)
				? body.comp_extent_provisional.filter((x: unknown) => typeof x === 'string')
				: [],
			name: typeof body?.site_name === 'string' && body.site_name
				? body.site_name : FALLBACK_NAME,
			dataSource: typeof body?.data_source === 'string' && body.data_source
				? body.data_source : FALLBACK_SOURCE,
			hasRadarca: body?.has_radarca !== false,
			// A backend older than this field had both or neither.
			hasRadarDisplay: typeof body?.has_radar_display === 'boolean'
				? body.has_radar_display : body?.has_radarca !== false,
			hasMount: body?.has_mount === true,
			hasServers: body?.has_servers === true,
			compositeProduct: typeof body?.composite_product === 'string'
				? body.composite_product : '',
			products: Array.isArray(body?.products)
				? body.products
						.filter((p: unknown): p is Product =>
							!!p && typeof (p as Product).id === 'string'
							&& typeof (p as Product).label === 'string')
				: null,
			momentPrefixes: parseMomentPrefixes(body?.moment_prefixes),
			productUnits: parseUnitTable(body?.product_units)
		};
	} catch {
		return miss;
	}
}
