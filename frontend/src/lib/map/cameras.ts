/**
 * The cameras on the map: what one is, and the text of its popup.
 *
 * The pictures come straight from the cameras' owners to the reader's browser.
 * `scripts/fetch_cameras.py` builds the list.
 */
import { svgEsc } from './gaugeChart';

/** One picture of a place. */
export interface CameraView {
	/** The owner's id for the camera. */
	id: string;
	/** What sets it apart from the others at its place. Empty for a single one. */
	name: string;
	/** Where its newest picture is. The address stays and the picture changes. */
	url: string;
	/** A small copy of the picture, for its age, where the owner has one. */
	thumb?: string;
	/** Its live stream, for the few cameras that have one that plays. */
	video?: string;
}

/** Whether an optional address is absent or one to load over HTTPS. */
const isOptionalUrl = (value: unknown): boolean =>
	value === undefined || (typeof value === 'string' && value.startsWith('https://'));

/** A place with one or more cameras. */
export interface CameraSite {
	name: string;
	owner: string;
	views: CameraView[];
}

const isView = (entry: unknown): entry is CameraView => {
	const v = entry as Partial<CameraView> | null;
	return typeof v?.id === 'string' && typeof v.name === 'string'
		&& typeof v.url === 'string' && v.url.startsWith('https://')
		&& isOptionalUrl(v.thumb) && isOptionalUrl(v.video);
};

/**
 * Tell whether a place's cameras may send a card in place of a picture.
 *
 * @param site The place.
 * @returns True for Caltrans's. See `isUnavailableCard`.
 */
export const hasCards = (site: CameraSite): boolean => site.owner === 'Caltrans';

/**
 * Tell whether a place has live video.
 *
 * @param site The place.
 * @returns True if one of its cameras has a stream.
 */
export const hasVideo = (site: CameraSite): boolean => site.views.some((v) => !!v.video);

/**
 * Read a place from the properties of its marker.
 *
 * @param props The properties. MapLibre hands a clicked feature's list over as JSON text.
 * @returns The place, with the views that have a picture's address.
 */
export function cameraSite(props: Readonly<Record<string, unknown>> | null): CameraSite {
	let views = props?.views;
	if (typeof views === 'string') {
		try {
			views = JSON.parse(views);
		} catch {
			views = []; // The popup says that there is no picture.
		}
	}
	return {
		name: String(props?.name ?? ''),
		owner: String(props?.owner ?? ''),
		views: Array.isArray(views) ? views.filter(isView) : []
	};
}

/**
 * Lay out a place's popup, before its pictures have arrived.
 *
 * @param site The place.
 * @returns Markup, with a `[data-camera]` element per view. `cameraFeed.ts` fills them in.
 */
export function cameraPopupHtml(site: CameraSite): string {
	const views = site.views.map((view) => {
		const label = [site.name, view.name].filter(Boolean).join(', ');
		const name = view.name ? `<span>${svgEsc(view.name)}</span>` : '';
		const video = view.video
			? `<video aria-label="${svgEsc(label)}, live" controls muted playsinline hidden></video>`
			: '';
		return `<div class="camera-view" data-camera="${svgEsc(view.id)}">`
			+ `<a href="${svgEsc(view.url)}" target="_blank" rel="noopener noreferrer"`
			+ ` aria-label="${svgEsc(label)}, full size">`
			+ `<img alt="${svgEsc(label)}" hidden></a>${video}`
			+ `<div class="camera-line">${name}<span class="gauge-muted" data-camera-status>`
			+ 'loading…</span><span class="sr-only" role="status" data-camera-news></span></div></div>';
	}).join('');
	return `<div class="gauge-popup camera-popup"><div class="gauge-title">${svgEsc(site.name)}</div>`
		+ `<div class="gauge-muted">${svgEsc(site.owner)}</div>`
		+ `${views || '<div class="gauge-muted">no picture</div>'}</div>`;
}

/** The edges of a box on the page, in CSS pixels. */
type Edges = Readonly<Record<'left' | 'right' | 'top' | 'bottom', number>>;

/**
 * Find how far to move the map so a popup on it is all in view.
 *
 * @param popup The popup's box.
 * @param room The map's box.
 * @param margin How much to keep clear along the map's edge, in pixels.
 * @returns The move as MapLibre's `panBy` takes it, [0, 0] when the popup fits. One too
 *     large for the map has its top left corner in view.
 */
export function panToFit(popup: Edges, room: Edges, margin: number): [number, number] {
	const along = (from: number, to: number, start: number, end: number): number =>
		Math.min(from - start - margin, Math.max(0, to - end + margin));
	return [
		along(popup.left, popup.right, room.left, room.right),
		along(popup.top, popup.bottom, room.top, room.bottom)
	];
}

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

/** A count and its unit, such as "1 day" or "3 days". */
const counted = (n: number, unit: string) => `${n} ${unit}${n === 1 ? '' : 's'}`;

/**
 * Say when a picture was taken, as "11:50Z · 2 min ago".
 *
 * @param at When, in milliseconds since the epoch.
 * @param now The current time. A picture from the future is from now, because
 *     the reader's clock can be behind.
 * @returns The text. A picture over a day old has its date in place of the hour.
 */
export function pictureTime(at: number, now: number): string {
	const age = Math.max(0, now - at);
	const iso = new Date(at).toISOString();
	if (age >= DAY_MS) {
		return `${iso.slice(0, 10)} · ${counted(Math.floor(age / DAY_MS), 'day')} ago`;
	}
	const ago = age >= HOUR_MS ? `${Math.floor(age / HOUR_MS)} h`
		: age >= MINUTE_MS ? `${Math.floor(age / MINUTE_MS)} min` : `${Math.floor(age / 1000)} s`;
	return `${iso.slice(11, 16)}Z · ${ago} ago`;
}

/** The size a picture is read at to tell whether it is a picture. */
export const SAMPLE = { width: 64, height: 48 } as const;

/**
 * Tell Caltrans's "Temporarily Unavailable" card from a picture.
 *
 * A camera that is down stays in service on Caltrans's list, and its address
 * serves this card with a fresh time. In a sample of 390 images on 2027-01-02,
 * all 108 cards were 91% white and 6% navy. The whitest of the others was 52%
 * white with no navy, from a camera with a fault, and the next was 23% white.
 *
 * @param pixels The image at any size, as RGBA bytes.
 * @param width Its width in pixels.
 * @returns True for the card.
 */
export function isUnavailableCard(pixels: ArrayLike<number>, width: number): boolean {
	const height = Math.floor(pixels.length / 4 / width);
	// The time is on a gray bar along the bottom.
	const end = Math.floor(height * 0.88) * width;
	if (end === 0) return false;
	let white = 0;
	let navy = 0;
	for (let i = 0; i < end; i += 1) {
		const r = pixels[4 * i];
		const g = pixels[4 * i + 1];
		const b = pixels[4 * i + 2];
		if (Math.min(r, g, b) >= 245) white += 1;
		else if (r < 90 && g < 90 && b < 200 && b - Math.max(r, g) > 40) navy += 1;
	}
	return white / end >= 0.8 && navy / end >= 0.02;
}
