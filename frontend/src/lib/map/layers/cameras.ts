/**
 * The places with a camera, each marked by a small camera above its spot.
 *
 * The marker stands above the spot rather than on it, because several cameras
 * are at a stream gauge, whose dot has to stay visible and clickable.
 */
import { PALETTE } from '../../palette';
import { cachedLoader } from './geography';
import type { LayerCtx, LayerModule, Theme } from './registry';

export const CAMERA_LAYER = 'camera-marker';
const CAMERA_SOURCE = 'cameras';

/** The profiles are slugs, which `$lib/site` has checked. */
export const camerasUrl = (profile: string) => `/data/cameras-${profile}.json`;

const COLOR = { light: '#5b2a86', dark: '#d9b8ff' };

/** How many image pixels make a CSS pixel, so the marker is sharp on a phone's screen. */
const PIXEL_RATIO = 3;
const SIZE = { width: 20, height: 14 } as const;

/** The camera, in a box of `SIZE`. The panel's row draws the same shape. */
export const CAMERA_PATH =
	'M3.5 2 H11.5 A1.5 1.5 0 0 1 13 3.5 V5.6 L18 2.8 V11.2 L13 8.4 V10.5 A1.5 1.5 0 0 1 11.5 12 '
	+ 'H3.5 A1.5 1.5 0 0 1 2 10.5 V3.5 A1.5 1.5 0 0 1 3.5 2 Z';

/** Draws an SVG document as an image MapLibre takes. */
type DrawSvg = (svg: string) => Promise<HTMLImageElement>;

async function drawSvg(svg: string): Promise<HTMLImageElement> {
	const image = new Image();
	image.src = `data:image/svg+xml,${encodeURIComponent(svg)}`;
	await image.decode();
	return image;
}

/**
 * Draw the marker for a theme.
 *
 * @param theme The theme.
 * @returns An SVG document, with an edge in the map's color around the camera.
 */
export function cameraSvg(theme: Theme): string {
	const { width, height } = SIZE;
	return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}"`
		+ ` width="${width * PIXEL_RATIO}" height="${height * PIXEL_RATIO}">`
		+ `<path d="${CAMERA_PATH}" fill="${COLOR[theme]}" stroke="${PALETTE[theme].canvas}"`
		+ ' stroke-width="1.5" stroke-linejoin="round" paint-order="stroke"/></svg>';
}

/** Where the profile comes from. Read on each pass, since it arrives after the map. */
export interface CameraSourceOptions {
	readonly profile: string;
	fetcher?: typeof fetch;
	draw?: DrawSvg;
}

/**
 * The camera overlay.
 *
 * @param options The profile, and what to fetch and draw with.
 * @returns A module the registry can apply.
 */
export function camerasLayer(options: CameraSourceOptions): LayerModule {
	let loader: { profile: string; load: ReturnType<typeof cachedLoader> } | null = null;

	return {
		id: 'cameras',
		layers: [CAMERA_LAYER],
		sources: [CAMERA_SOURCE],
		async build(ctx: LayerCtx): Promise<void> {
			const { profile, fetcher = fetch, draw = drawSvg } = options;
			if (!profile) return;
			if (loader?.profile !== profile) {
				loader = { profile, load: cachedLoader(camerasUrl(profile)) };
			}
			const icon = `camera-${ctx.theme}`;
			const [data, image] = await Promise.all([loader.load(fetcher), draw(cameraSvg(ctx.theme))]);
			if (!ctx.alive() || ctx.map.getSource(CAMERA_SOURCE)) return;
			if (!ctx.map.hasImage(icon)) ctx.map.addImage(icon, image, { pixelRatio: PIXEL_RATIO });
			ctx.map.addSource(CAMERA_SOURCE, { type: 'geojson', data });
			ctx.map.addLayer(
				{
					id: CAMERA_LAYER,
					type: 'symbol',
					source: CAMERA_SOURCE,
					layout: {
						'icon-image': icon,
						'icon-size': 1,
						'icon-anchor': 'bottom',
						'icon-offset': [0, -6],
						'icon-allow-overlap': true,
						'icon-ignore-placement': true,
						'text-field': ['step', ['zoom'], '', 11, ['get', 'name']],
						'text-size': 12,
						'text-max-width': 11,
						'text-anchor': 'bottom',
						'text-offset': [0, -1.8],
						'text-optional': true,
						'text-font': ['Stadia Regular']
					},
					paint: {
						'text-color': COLOR[ctx.theme],
						'text-halo-color': PALETTE[ctx.theme].canvas,
						'text-halo-width': 1.3
					}
				},
				ctx.before(CAMERA_LAYER)
			);
		}
	};
}
