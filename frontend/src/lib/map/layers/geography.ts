/**
 * Watershed outlines, rivers, and dams.
 *
 * They sit under the radar markers and stay muted against the basemap in
 * either theme, because they frame the rainfall drawn over them rather than
 * being the subject of the map.
 *
 * Each is its own module, so a theme swap that stops one mid-fetch leaves the
 * others alone. The files are built by scripts/fetch_hydrology.py, apart from
 * the watersheds.
 */
import type { ExpressionSpecification } from 'maplibre-gl';

import { PALETTE } from '../../palette';
import type { LayerCtx, LayerModule, Theme } from './registry';

/** Where each file lives, served from the frontend's static tree. */
export const WATERSHEDS_URL = '/data/watersheds-huc8-norcal.geojson';
export const RIVERS_URL = '/data/rivers-norcal.json';
export const DAMS_URL = '/data/dams-norcal.json';

/**
 * Fetch and cache one collection.
 *
 * The files are static and up to a few megabytes, and the overlays are rebuilt
 * on every theme swap, so refetching on each would spend the network for
 * nothing. The promise is kept rather than the data, so a second pass that
 * starts during the fetch shares it.
 *
 * @param url The file.
 * @returns A function that gives the collection, and rejects for anything else.
 */
export function cachedLoader(
	url: string
): (fetcher: typeof fetch) => Promise<GeoJSON.FeatureCollection> {
	let cached: Promise<GeoJSON.FeatureCollection> | null = null;
	const load = async (fetcher: typeof fetch) => {
		const r = await fetcher(url);
		if (!r.ok) throw new Error(`${url} returned HTTP ${r.status}`);
		const data = (await r.json()) as GeoJSON.FeatureCollection | null;
		if (!Array.isArray(data?.features)) throw new Error(`${url} is not a feature collection`);
		return data;
	};
	return async (fetcher: typeof fetch) => {
		cached ??= load(fetcher);
		try {
			return await cached;
		} catch (e) {
			// The next pass asks again.
			cached = null;
			throw e;
		}
	};
}

const loadWatersheds = cachedLoader(WATERSHEDS_URL);
const loadRivers = cachedLoader(RIVERS_URL);
const loadDams = cachedLoader(DAMS_URL);

/** Theme-keyed colors, kept beside the layer that paints with them. */
const WATERSHED_LINE = { light: '#3d3a66', dark: '#5a8aa0' };
const WATERSHED_TEXT = { light: '#3d3a66', dark: '#86a5b3' };
const RIVER_LINE = { light: '#1f6fb5', dark: '#4c8db3' };
const RIVER_TEXT = { light: '#0d4a80', dark: '#8fc3df' };
const DAM_RING = { light: '#6b2f06', dark: '#e0b070' };
const DAM_TEXT = { light: '#5a2a08', dark: '#e8c493' };
const HALO = { light: PALETTE.light.canvas, dark: PALETTE.dark.canvas };

const pick = (table: Record<Theme, string>, t: Theme) => table[t];

/**
 * Where to write a watershed's name.
 *
 * MapLibre would label each tile's piece of an outline, which repeats the name
 * across the larger ones. The point is the centroid of the largest ring.
 *
 * @param geometry A Polygon or a MultiPolygon.
 * @returns Longitude and latitude, or null for another shape or an empty one.
 */
export function labelPoint(geometry?: GeoJSON.Geometry | null): [number, number] | null {
	const polygons = geometry?.type === 'Polygon' ? [geometry.coordinates]
		: geometry?.type === 'MultiPolygon' ? geometry.coordinates : [];
	let best: [number, number] | null = null;
	let bestArea = 0;
	for (const [ring] of polygons) {
		let area = 0;
		let x = 0;
		let y = 0;
		for (let i = 1; i < (ring?.length ?? 0); i += 1) {
			const [x0, y0] = ring[i - 1];
			const [x1, y1] = ring[i];
			const cross = x0 * y1 - x1 * y0;
			area += cross;
			x += (x0 + x1) * cross;
			y += (y0 + y1) * cross;
		}
		if (Math.abs(area) <= bestArea) continue;
		bestArea = Math.abs(area);
		best = [x / (3 * area), y / (3 * area)];
	}
	return best;
}

/**
 * Make one labeled point per watershed.
 *
 * @param outlines The watershed outlines.
 * @returns The points, with the `NAME` of each.
 */
function watershedNames(outlines: GeoJSON.FeatureCollection): GeoJSON.FeatureCollection {
	const features: GeoJSON.Feature[] = [];
	for (const { properties, geometry } of outlines.features) {
		const at = labelPoint(geometry);
		if (!at) continue;
		features.push({
			type: 'Feature',
			properties: { NAME: properties?.NAME ?? '' },
			geometry: { type: 'Point', coordinates: at }
		});
	}
	return { type: 'FeatureCollection', features };
}

/**
 * HUC-8 watershed boundaries and their names.
 *
 * Thin and faint. They cover the whole domain, and at full weight they read
 * as the subject rather than as the reference frame for the rainfall drawn
 * over them.
 */
export const watershedsLayer: LayerModule = {
	id: 'watersheds',
	layers: ['watershed-label', 'watershed-line'],
	sources: ['watershed-names', 'watersheds'],
	async build(ctx: LayerCtx): Promise<void> {
		const data = await loadWatersheds(fetch);
		// The theme may have swapped while the fetch was in flight, which
		// replaces the style and with it every source this would attach to.
		if (!ctx.alive() || ctx.map.getSource('watersheds')) return;
		ctx.map.addSource('watersheds', { type: 'geojson', data });
		ctx.map.addSource('watershed-names', { type: 'geojson', data: watershedNames(data) });
		ctx.map.addLayer(
			{
				id: 'watershed-line',
				type: 'line',
				source: 'watersheds',
				paint: {
					'line-color': pick(WATERSHED_LINE, ctx.theme),
					'line-width': 0.8,
					'line-opacity': 0.5,
					'line-dasharray': [4, 2]
				}
			},
			ctx.before('watershed-line')
		);
		ctx.map.addLayer(
			{
				id: 'watershed-label',
				type: 'symbol',
				source: 'watershed-names',
				minzoom: 7.5,
				maxzoom: 12,
				layout: {
					'text-field': ['get', 'NAME'],
					'text-transform': 'uppercase',
					'text-letter-spacing': 0.14,
					'text-size': 12,
					'text-max-width': 9,
					'text-padding': 8,
					'text-font': ['Stadia Regular']
				},
				paint: {
					'text-color': pick(WATERSHED_TEXT, ctx.theme),
					'text-halo-color': pick(HALO, ctx.theme),
					'text-halo-width': 1.2
				}
			},
			ctx.before('watershed-label')
		);
	}
};

/** A river's Strahler stream order, 2 for a creek and 8 for the Sacramento. */
const ORDER: ExpressionSpecification = ['get', 'order'];

/** The smallest stream drawn at a zoom, so a wide view shows only the rivers. */
const DRAWN: ExpressionSpecification =
	['>=', ORDER, ['step', ['zoom'], 6, 7, 5, 8, 4, 9, 3, 10, 1]];

/** The smallest stream named at a zoom, a step behind the lines. */
const NAMED: ExpressionSpecification =
	['all', ['has', 'name'], ['>=', ORDER, ['step', ['zoom'], 6, 8, 5, 9, 4, 10, 3, 11, 1]]];

/** Rivers and creeks, wider for a larger one, with the name along the line. */
export const riversLayer: LayerModule = {
	id: 'rivers',
	layers: ['river-label', 'river-line'],
	sources: ['river-names', 'rivers'],
	async build(ctx: LayerCtx): Promise<void> {
		const data = await loadRivers(fetch);
		if (!ctx.alive() || ctx.map.getSource('rivers')) return;
		ctx.map.addSource('rivers', { type: 'geojson', data });
		// Text can't follow a river's bends, and MapLibre leaves it out where
		// it would have to. These lines are straightened by up to 10 px for it.
		ctx.map.addSource('river-names', { type: 'geojson', data, tolerance: 10 });
		ctx.map.addLayer(
			{
				id: 'river-line',
				type: 'line',
				source: 'rivers',
				filter: DRAWN,
				layout: { 'line-cap': 'round', 'line-join': 'round' },
				paint: {
					'line-color': pick(RIVER_LINE, ctx.theme),
					'line-width': ['interpolate', ['linear'], ['zoom'],
						7, ['*', ORDER, 0.22], 12, ['*', ORDER, 0.5]],
					'line-opacity': 0.85
				}
			},
			ctx.before('river-line')
		);
		ctx.map.addLayer(
			{
				id: 'river-label',
				type: 'symbol',
				source: 'river-names',
				filter: NAMED,
				layout: {
					'symbol-placement': 'line',
					'symbol-sort-key': ['-', 0, ORDER],
					'symbol-spacing': 190,
					'text-field': ['get', 'name'],
					'text-size': ['interpolate', ['linear'], ORDER, 3, 12, 7, 14],
					'text-letter-spacing': 0.06,
					'text-max-angle': 55,
					'text-padding': 6,
					'text-font': ['Stadia Italic']
				},
				paint: {
					'text-color': pick(RIVER_TEXT, ctx.theme),
					'text-halo-color': pick(HALO, ctx.theme),
					'text-halo-width': 1.4
				}
			},
			ctx.before('river-label')
		);
	}
};

/** What a reservoir can hold, in acre-feet, and 0 where it isn't listed. */
const STORAGE: ExpressionSpecification = ['coalesce', ['get', 'storage_af'], 0];

/**
 * Dams, as a ring that grows with the storage, and their names.
 *
 * A ring rather than a dot, which would look like a stream gauge. The label is
 * removed first, because MapLibre refuses to drop a source that any layer still
 * references. The id says reservoirs because saved settings and links do.
 */
export const reservoirsLayer: LayerModule = {
	id: 'reservoirs',
	layers: ['reservoir-label', 'reservoir-marker'],
	sources: ['reservoirs'],
	async build(ctx: LayerCtx): Promise<void> {
		const data = await loadDams(fetch);
		if (!ctx.alive() || ctx.map.getSource('reservoirs')) return;
		ctx.map.addSource('reservoirs', { type: 'geojson', data });
		ctx.map.addLayer(
			{
				id: 'reservoir-marker',
				type: 'circle',
				source: 'reservoirs',
				filter: ['>=', STORAGE, ['step', ['zoom'], 100_000, 8, 10_000, 9, 1_000, 10, 0]],
				paint: {
					'circle-radius': ['interpolate', ['linear'], STORAGE,
						0, 3, 10_000, 3.5, 100_000, 4.5, 1_000_000, 6.5],
					'circle-color': pick(HALO, ctx.theme),
					'circle-stroke-color': pick(DAM_RING, ctx.theme),
					'circle-stroke-width': 2
				}
			},
			ctx.before('reservoir-marker')
		);
		ctx.map.addLayer(
			{
				id: 'reservoir-label',
				type: 'symbol',
				source: 'reservoirs',
				filter: ['>=', STORAGE,
					['step', ['zoom'], 300_000, 8, 100_000, 9, 10_000, 10, 1_000, 11, 0]],
				layout: {
					'symbol-sort-key': ['-', 0, STORAGE],
					'text-field': ['get', 'name'],
					'text-size': 12,
					'text-max-width': 9,
					'text-variable-anchor': ['left', 'right', 'top', 'bottom'],
					'text-radial-offset': 0.8,
					'text-justify': 'auto',
					'text-font': ['Stadia Regular']
				},
				paint: {
					'text-color': pick(DAM_TEXT, ctx.theme),
					'text-halo-color': pick(HALO, ctx.theme),
					'text-halo-width': 1.3
				}
			},
			ctx.before('reservoir-label')
		);
	}
};
