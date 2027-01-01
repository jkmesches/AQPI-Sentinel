/**
 * The basemap of each theme, and the color changes the light one needs.
 *
 * Stadia's outdoors style is drawn to be read on its own. Under radar imagery
 * its cream land is glaring and its orange roads look like strong echoes, so
 * the land is darker here and the roads are a warm gray.
 */
import type { Theme } from './layers/registry';

const STYLES = 'https://tiles.stadiamaps.com/styles';

/**
 * Give the basemap's style for a theme.
 *
 * @param theme The theme in use.
 * @returns The address of a MapLibre style.
 */
export function basemapUrl(theme: Theme): string {
	return theme === 'light' ? `${STYLES}/outdoors.json` : `${STYLES}/alidade_smooth_dark.json`;
}

/** The part of a MapLibre map this module uses. */
export interface PaintableMap {
	getLayer(id: string): unknown;
	getStyle(): { layers?: { id: string; type: string }[] } | undefined;
	setPaintProperty(id: string, name: string, value: unknown): void;
	setLayoutProperty(id: string, name: string, value: unknown): void;
}

/** The part of a MapLibre map that changes its style. */
export interface RestylableMap {
	getTerrain(): unknown;
	setTerrain(terrain: null): unknown;
	setStyle(url: string, options: { diff: false }): unknown;
	once(event: 'style.load', listener: () => void): unknown;
}

/**
 * Put another theme's basemap on the map, which takes all other layers off it.
 *
 * `styledata` can't tell when to put them back, because the old style still
 * fires it while the new one is being fetched. Without a diff, `style.load`
 * fires once, for the new style.
 *
 * @param map The map.
 * @param theme The theme to show.
 * @param wanted Whether a theme is still the one to show, since a second switch
 *     can come during the fetch.
 * @param ready Called when layers can be added again.
 */
export function swapBasemap(
	map: RestylableMap,
	theme: Theme,
	wanted: (theme: Theme) => boolean,
	ready: () => void
): void {
	// The mesh keeps drawing from the old style otherwise, which is an error.
	// A style that is still loading has no mesh, and refuses to be asked for none.
	if (map.getTerrain()) map.setTerrain(null);
	map.setStyle(basemapUrl(theme), { diff: false });
	map.once('style.load', () => {
		if (wanted(theme)) ready();
	});
}

const LAND = '#e9dfc9';
const WATER = '#8dbde6';
const ROAD = '#f4ecdc';
const ROAD_EDGE = '#b9ab95';

/** New colors by layer, for the layers that are one of a kind. */
const FILLS: readonly [string, string, string][] = [
	['background', 'background-color', LAND],
	['water', 'fill-color', WATER],
	['waterway-other', 'line-color', WATER],
	['waterway-stream-canal', 'line-color', WATER],
	['waterway-river', 'line-color', WATER]
];

/** Roads, bridges, and tunnels, apart from paths and railways. */
const ROADS = /^(highway|bridge|tunnel)-(?!path|railway|name|shield|area)/;

/** Park names, which are brown like the dams' and crowd them, and shops and the like. */
const HIDDEN = /^(park-(reserve|national)|poi-level-\d)$/;

/**
 * Recolor the light basemap and thin out its labels, once its style has loaded.
 *
 * A layer that Stadia has renamed keeps its own color.
 *
 * @param map The map.
 * @param theme The theme in use. The dark basemap is left as it is.
 */
export function tuneBasemap(map: PaintableMap, theme: Theme): void {
	if (theme !== 'light') return;
	for (const [id, property, color] of FILLS) {
		if (map.getLayer(id)) map.setPaintProperty(id, property, color);
	}
	for (const { id, type } of map.getStyle()?.layers ?? []) {
		if (HIDDEN.test(id)) map.setLayoutProperty(id, 'visibility', 'none');
		if (type !== 'line' || !ROADS.test(id)) continue;
		map.setPaintProperty(id, 'line-color', id.endsWith('-casing') ? ROAD_EDGE : ROAD);
	}
}
