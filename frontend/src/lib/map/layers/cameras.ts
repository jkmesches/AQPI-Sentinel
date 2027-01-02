/**
 * The places with a camera, each marked by a small camera above its spot.
 *
 * The marker stands above the spot rather than on it, because several cameras
 * are at a stream gauge, whose dot has to stay visible and clickable. Its shape
 * says whether the camera has live video, and its shade how new the picture is.
 */
import type { ExpressionSpecification } from 'maplibre-gl';

import { PALETTE } from '../../palette';
import { CameraAges, type CameraAge } from '../cameraAges';
import { BROWSER, type PictureTools } from '../cameraPicture';
import { cameraSite, hasVideo, type CameraSite } from '../cameras';
import { cachedLoader } from './geography';
import type { LayerCtx, LayerModule, MapLike, Theme } from './registry';

export const CAMERA_LAYER = 'camera-marker';
const CAMERA_SOURCE = 'cameras';

/** The profiles are slugs, which `$lib/site` has checked. */
export const camerasUrl = (profile: string) => `/data/cameras-${profile}.json`;

/** What the shades mean, newest first, as the panel's key names them. */
export const CAMERA_AGES: readonly { id: CameraAge; name: string; meaning: string }[] = [
	{ id: 'new', name: 'new', meaning: 'Picture from the last 90 minutes' },
	{ id: 'today', name: 'today', meaning: 'Picture from the last 24 hours' },
	{ id: 'old', name: 'old', meaning: 'Older picture, or the camera is down' }
];

/**
 * The marker's colors. The old ones are gray, so they step back from the rest.
 *
 * All have a contrast of at least 3:1 with the map's and the panel's ground.
 */
export const CAMERA_COLORS: Readonly<Record<Theme, Readonly<Record<CameraAge, string>>>> = {
	light: { new: '#5b2a86', today: '#7e4fae', old: '#777770' },
	dark: { new: '#d9b8ff', today: '#a98ad0', old: '#616a63' }
};

/** How often the cameras are asked how new their pictures are. Caltrans's change as often. */
const REFRESH_MS = 5 * 60_000;

/** How many image pixels make a CSS pixel, so the marker is sharp on a phone's screen. */
const PIXEL_RATIO = 3;
const SIZE = { width: 20, height: 14 } as const;

/** What a place's cameras send. A place with one live video counts as video. */
export type CameraKind = 'video' | 'photo';

/**
 * What the shapes mean, as the panel's key names them.
 *
 * `path` is the shape in a box of `SIZE`, filled by the even-odd rule. The photo
 * camera's lens is a hole, and both stand on the same line.
 */
export const CAMERA_KINDS: readonly {
	id: CameraKind; name: string; meaning: string; path: string;
}[] = [
	{
		id: 'video', name: 'video', meaning: 'Live video',
		path: 'M3.5 2 H11.5 A1.5 1.5 0 0 1 13 3.5 V5.6 L18 2.8 V11.2 L13 8.4 V10.5 '
			+ 'A1.5 1.5 0 0 1 11.5 12 H3.5 A1.5 1.5 0 0 1 2 10.5 V3.5 A1.5 1.5 0 0 1 3.5 2 Z'
	},
	{
		id: 'photo', name: 'photo', meaning: 'Newest picture',
		path: 'M7.8 1.5 H12.2 L13.4 3.5 H15.5 A1.5 1.5 0 0 1 17 5 V10.5 A1.5 1.5 0 0 1 15.5 12 '
			+ 'H4.5 A1.5 1.5 0 0 1 3 10.5 V5 A1.5 1.5 0 0 1 4.5 3.5 H6.6 Z '
			+ 'M10 5 A2.6 2.6 0 1 0 10 10.2 A2.6 2.6 0 1 0 10 5 Z'
	}
];
const PATHS = Object.fromEntries(CAMERA_KINDS.map(({ id, path }) => [id, path])) as
	Readonly<Record<CameraKind, string>>;

/** Draws an SVG document as an image MapLibre takes. */
type DrawSvg = (svg: string) => Promise<HTMLImageElement>;

async function drawSvg(svg: string): Promise<HTMLImageElement> {
	const image = new Image();
	image.src = `data:image/svg+xml,${encodeURIComponent(svg)}`;
	await image.decode();
	return image;
}

/**
 * Draw the marker.
 *
 * @param theme The theme.
 * @param kind What the cameras send.
 * @param age How new the picture is.
 * @returns An SVG document, with an edge in the map's color around the camera.
 */
export function cameraSvg(theme: Theme, kind: CameraKind, age: CameraAge): string {
	const { width, height } = SIZE;
	return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}"`
		+ ` width="${width * PIXEL_RATIO}" height="${height * PIXEL_RATIO}">`
		+ `<path d="${PATHS[kind]}" fill-rule="evenodd" fill="${CAMERA_COLORS[theme][age]}"`
		+ ` stroke="${PALETTE[theme].canvas}" stroke-width="1.5" stroke-linejoin="round"`
		+ ' paint-order="stroke"/></svg>';
}

/** Draws a new picture's marker over an old one's. */
const NEWEST_ON_TOP: ExpressionSpecification = ['match', ['get', 'age'], 'new', 2, 'today', 1, 0];

/** A source whose data can be replaced in place. */
interface DataSource {
	setData(data: GeoJSON.FeatureCollection): unknown;
}

const holdsData = (source: unknown): source is DataSource =>
	typeof (source as Partial<DataSource> | null | undefined)?.setData === 'function';

/** The overlay, with a way to bring its shades up to date. */
export interface CameraLayer extends LayerModule {
	/**
	 * Bring the shades up to date, and ask the cameras again if it is time.
	 *
	 * All are asked at 5-minute intervals, and ones that didn't answer at each
	 * call. Each answer shows at once, on the map of the latest call. Does
	 * nothing while the layer is off.
	 *
	 * @param map The map.
	 * @param alive Whether the map can still be drawn on. Asked again at each answer.
	 * @returns A promise that settles when all have answered.
	 */
	refresh(map: MapLike, alive: () => boolean): Promise<void>;
}

/** Where the profile comes from. Read on each pass, since it arrives after the map. */
export interface CameraSourceOptions {
	readonly profile: string;
	fetcher?: typeof fetch;
	draw?: DrawSvg;
	tools?: PictureTools;
	/** The clock, in milliseconds since the epoch. */
	now?: () => number;
}

/** The camera list as the map draws it, and the places in it. */
interface CameraList {
	profile: string;
	data: GeoJSON.FeatureCollection;
	sites: CameraSite[];
}

/**
 * The camera overlay.
 *
 * @param options The profile, and what to fetch and draw with.
 * @returns A module the registry can apply.
 */
export function camerasLayer(options: CameraSourceOptions): CameraLayer {
	const { draw = drawSvg, now = Date.now, tools = BROWSER } = options;
	const ages = new CameraAges(tools);
	let loader: { profile: string; load: ReturnType<typeof cachedLoader> } | null = null;
	let list: CameraList | null = null;
	let askedAt = -Infinity;
	let round: Promise<void> | null = null;
	/** Where to draw. A change of theme makes a new one, also during a round. */
	let target: { map: MapLike; alive: () => boolean } | null = null;

	const loadList = async (profile: string): Promise<CameraList> => {
		if (loader?.profile !== profile) {
			loader = { profile, load: cachedLoader(camerasUrl(profile)) };
		}
		const data = await loader.load(options.fetcher ?? fetch);
		return { profile, data, sites: data.features.map((f) => cameraSite(f.properties)) };
	};
	const shaded = ({ data, sites }: CameraList): GeoJSON.FeatureCollection => ({
		...data,
		features: data.features.map((f, i) => {
			const kind: CameraKind = hasVideo(sites[i]) ? 'video' : 'photo';
			return { ...f, properties: { ...f.properties, kind, age: ages.of(sites[i], now()) } };
		})
	});
	const show = (): void => {
		const source = target?.alive() ? target.map.getSource(CAMERA_SOURCE) : null;
		if (list && holdsData(source)) source.setData(shaded(list));
	};
	const refresh = async (map: MapLike, alive: () => boolean): Promise<void> => {
		if (!list || !alive() || !map.getSource(CAMERA_SOURCE)) return;
		target = { map, alive };
		// Also without new answers, since the pictures have aged.
		show();
		// The computer's clock can also be set back.
		const due = Math.abs(now() - askedAt) >= REFRESH_MS;
		if (!round && (due || ages.someFailed)) {
			if (due) askedAt = now();
			round = ages.refresh(list.sites, { failedOnly: !due, onAnswer: show })
				.finally(() => { round = null; });
		}
		await round;
	};
	const addIcons = async (theme: Theme): Promise<[string, HTMLImageElement][]> =>
		Promise.all(CAMERA_KINDS.flatMap(({ id: kind }) =>
			CAMERA_AGES.map(async ({ id: age }): Promise<[string, HTMLImageElement]> =>
				[`camera-${theme}-${kind}-${age}`, await draw(cameraSvg(theme, kind, age))])));

	return {
		id: 'cameras',
		layers: [CAMERA_LAYER],
		sources: [CAMERA_SOURCE],
		refresh,
		async build(ctx: LayerCtx): Promise<void> {
			if (!options.profile) return;
			const [loaded, icons] = await Promise.all(
				[loadList(options.profile), addIcons(ctx.theme)]);
			if (!ctx.alive() || ctx.map.getSource(CAMERA_SOURCE)) return;
			list = loaded;
			for (const [name, image] of icons) {
				if (!ctx.map.hasImage(name)) {
					ctx.map.addImage(name, image, { pixelRatio: PIXEL_RATIO });
				}
			}
			ctx.map.addSource(CAMERA_SOURCE, { type: 'geojson', data: shaded(list) });
			ctx.map.addLayer(
				{
					id: CAMERA_LAYER,
					type: 'symbol',
					source: CAMERA_SOURCE,
					layout: {
						'symbol-sort-key': NEWEST_ON_TOP,
						'icon-image':
							['concat', `camera-${ctx.theme}-`, ['get', 'kind'], '-', ['get', 'age']],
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
						'text-color': CAMERA_COLORS[ctx.theme].new,
						'text-halo-color': PALETTE[ctx.theme].canvas,
						'text-halo-width': 1.3
					}
				},
				ctx.before(CAMERA_LAYER)
			);
			void refresh(ctx.map, ctx.alive);
		}
	};
}
