/**
 * Keeping the pictures in an open camera popup up to date.
 */
import { whileVisible } from '../whileVisible';
import { askPicture, BROWSER, type PictureTools } from './cameraPicture';
import { hasCards, pictureTime, type CameraSite, type CameraView } from './cameras';
import { playLive, type VideoElement, type VideoState } from './cameraVideo';

/**
 * How often the pictures are asked for.
 *
 * Caltrans's change every 5 minutes (20 cameras watched on 2027-01-02), and
 * USGS's every 15 to 60.
 */
export const REFRESH_MS = 30_000;

/** What the feed uses of the browser. Overridable for tests. */
export interface FeedOptions extends Partial<PictureTools> {
	/** The current time, in milliseconds since the epoch. */
	now?: () => number;
	/** Calls a function at an interval while the page is on screen. Gives a way to stop. */
	repeat?: (tick: () => void, everyMs: number) => () => void;
	/** Plays a live stream. Gives a way to stop. */
	play?: (video: VideoElement, url: string, onChange: (state: VideoState) => void) => () => void;
}

/** One camera's place in the popup, and what is in it. */
class CameraFrame {
	readonly #view: CameraView;
	readonly #mayBeCard: boolean;
	readonly #box: Element;
	readonly #link: HTMLElement | null;
	readonly #image: HTMLImageElement | null;
	readonly #video: HTMLVideoElement | null;
	readonly #status: Element | null;
	readonly #news: Element | null;
	readonly #use: Required<FeedOptions>;
	#takenAt: number | null = null;
	#stamp: string | null = null;
	#shown = '';
	#down = false;
	#reached = true;
	#asked = false;
	#videoState: VideoState = 'off';
	#busy = false;
	#stopVideo: (() => void) | null = null;

	constructor(box: Element, view: CameraView, mayBeCard: boolean, use: Required<FeedOptions>) {
		this.#view = view;
		this.#mayBeCard = mayBeCard;
		this.#box = box;
		this.#link = box.querySelector('a');
		this.#image = box.querySelector('img');
		this.#video = box.querySelector('video');
		this.#status = box.querySelector('[data-camera-status]');
		this.#news = box.querySelector('[data-camera-news]');
		this.#use = use;
	}

	/** Start the live video, if the camera has one. The picture shows until it runs. */
	start(): void {
		if (!this.#video || !this.#view.video) return;
		this.#stopVideo = this.#use.play(this.#video, this.#view.video, (state) => {
			this.#videoState = state;
			this.#describe();
		});
	}

	/** Ask for the picture, and show it if it is new. One request at a time. */
	async refresh(stop: AbortSignal): Promise<void> {
		if (this.#busy) return;
		this.#busy = true;
		try {
			await this.#load(stop);
			this.#reached = true;
		} catch (e) {
			this.#reached = false;
			if (!stop.aborted) console.warn('camera: no picture from', this.#view.url, e);
		} finally {
			this.#busy = false;
		}
		if (stop.aborted) return;
		this.#asked = true;
		this.#describe();
	}

	/** Stop the video and let go of the picture, when the popup has closed. */
	release(): void {
		this.#stopVideo?.();
		if (this.#shown) URL.revokeObjectURL(this.#shown);
		this.#shown = '';
	}

	async #load(stop: AbortSignal): Promise<void> {
		const answer = await askPicture(
			{ url: this.#view.url, mayBeCard: this.#mayBeCard, known: this.#stamp, stop }, this.#use);
		if (!answer || stop.aborted) return;
		this.#stamp = answer.stamp;
		this.#down = answer.card;
		// A card's time is when it was made, and the last picture keeps its own.
		if (answer.card) return;
		this.#takenAt = answer.takenAt;
		await this.#show(answer.file);
	}

	async #show(file: Blob): Promise<void> {
		const before = this.#shown;
		this.#shown = URL.createObjectURL(file);
		if (this.#image) this.#image.src = this.#shown;
		if (before) URL.revokeObjectURL(before);
		if (!this.#image) return;
		// The picture's box stays until the picture has a size. Without it the popup shrinks
		// for a moment, MapLibre turns it over, and it grows past the map's edge. The file is
		// known to be a picture, so a refusal costs no more than that.
		await this.#image.decode().catch(() => undefined);
		this.#image.hidden = false;
	}

	/** Show the video or the picture, and say how new it is. */
	#describe(): void {
		const onVideo = this.#videoState !== 'off';
		const focused = this.#box.ownerDocument?.activeElement ?? null;
		const hadFocus = focused !== null
			&& (focused === this.#video || focused === this.#link);
		if (this.#video) this.#video.hidden = !onVideo;
		if (this.#link) this.#link.hidden = onVideo || (this.#asked && !this.#shown);
		// Hiding the element with the focus would send a keyboard back to the top of the page.
		const shown = onVideo ? this.#video : this.#link;
		if (hadFocus && shown !== focused && !shown?.hidden) shown?.focus({ preventScroll: true });
		const news = this.#newsText();
		if (this.#status) this.#status.textContent = onVideo ? news : this.#pictureStatus();
		// Only when it changes, since a screen reader says it aloud each time.
		if (this.#news && this.#news.textContent !== news) this.#news.textContent = news;
	}

	/** What changed about the camera, without the picture's age, which always changes. */
	#newsText(): string {
		if (this.#videoState === 'live') return 'live';
		if (this.#videoState === 'waiting') return 'press play for live video';
		if (!this.#asked) return '';
		if (this.#down) return 'camera unavailable';
		return this.#reached ? '' : this.#shown ? 'no newer picture' : 'no picture';
	}

	#pictureStatus(): string {
		if (!this.#asked) return 'loading…';
		const time = this.#shown && this.#takenAt !== null
			? pictureTime(this.#takenAt, this.#use.now()) : '';
		return [time, this.#newsText()].filter(Boolean).join(' · ');
	}
}

/**
 * Show a place's pictures in its popup, and keep them new until stopped.
 *
 * @param popup The popup's element, with the markup of `cameraPopupHtml`.
 * @param site The place.
 * @param options What to use of the browser.
 * @returns A function that stops the requests and lets go of the pictures.
 */
export function watchCameras(
	popup: Element, site: CameraSite, options: FeedOptions = {}
): () => void {
	const use = { ...BROWSER, now: Date.now, repeat: whileVisible, play: playLive, ...options };
	const boxes = [...popup.querySelectorAll('[data-camera]')];
	const frames = site.views.flatMap((view, i) =>
		(boxes[i] ? [new CameraFrame(boxes[i], view, hasCards(site), use)] : []));
	const stop = new AbortController();
	const refresh = (): void => {
		for (const frame of frames) void frame.refresh(stop.signal);
	};
	for (const frame of frames) frame.start();
	refresh();
	const end = use.repeat(refresh, REFRESH_MS);
	return () => {
		end();
		stop.abort();
		for (const frame of frames) frame.release();
	};
}
