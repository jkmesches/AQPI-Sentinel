/**
 * Keeping the pictures in an open camera popup up to date.
 *
 * A request names the picture the browser already has, so the owner answers in
 * a few bytes until there is a new one. That makes asking often cheap.
 */
import { whileVisible } from '../whileVisible';
import { isUnavailableCard, pictureTime, SAMPLE, type CameraSite } from './cameras';

/**
 * How often the pictures are asked for.
 *
 * Caltrans's change every 5 minutes (20 cameras watched on 2027-01-02), and
 * USGS's every 15 to 60.
 */
export const REFRESH_MS = 30_000;
const FETCH_TIMEOUT_MS = 15_000;

/** Read an image file's pixels at the size of `SAMPLE`. */
type ReadPixels = (file: Blob) => Promise<ArrayLike<number>>;

/** What the feed uses of the browser. Overridable for tests. */
export interface FeedOptions {
	fetcher?: typeof fetch;
	/** The current time, in milliseconds since the epoch. */
	now?: () => number;
	/** Calls a function at an interval while the page is on screen. Gives a way to stop. */
	repeat?: (tick: () => void, everyMs: number) => () => void;
	readPixels?: ReadPixels;
}

async function readPixels(file: Blob): Promise<ArrayLike<number>> {
	const image = await createImageBitmap(file);
	try {
		const canvas = document.createElement('canvas');
		canvas.width = SAMPLE.width;
		canvas.height = SAMPLE.height;
		const pen = canvas.getContext('2d');
		if (!pen) throw new Error('no 2D canvas');
		// Smoothing would blend the card's letters into its white.
		pen.imageSmoothingEnabled = false;
		pen.drawImage(image, 0, 0, SAMPLE.width, SAMPLE.height);
		return pen.getImageData(0, 0, SAMPLE.width, SAMPLE.height).data;
	} finally {
		image.close();
	}
}

/** One camera's place in the popup, and the picture that is in it. */
class CameraFrame {
	readonly #url: string;
	readonly #mayBeCard: boolean;
	readonly #link: HTMLElement | null;
	readonly #image: HTMLImageElement | null;
	readonly #status: Element | null;
	readonly #use: Required<FeedOptions>;
	/** When the newest answer's picture was taken, and the header that said so. */
	#takenAt: number | null = null;
	#stamp: string | null = null;
	#shown = '';
	#down = false;
	#busy = false;

	constructor(box: Element, url: string, mayBeCard: boolean, use: Required<FeedOptions>) {
		this.#url = url;
		this.#mayBeCard = mayBeCard;
		this.#link = box.querySelector('a');
		this.#image = box.querySelector('img');
		this.#status = box.querySelector('[data-camera-status]');
		this.#use = use;
	}

	/** Ask for the picture, and show it if it is new. One request at a time. */
	async refresh(stop: AbortSignal): Promise<void> {
		if (this.#busy) return;
		this.#busy = true;
		let reached = false;
		try {
			await this.#load(stop);
			reached = true;
		} catch (e) {
			if (!stop.aborted) console.warn('camera: no picture from', this.#url, e);
		} finally {
			this.#busy = false;
		}
		if (!stop.aborted) this.#describe(reached);
	}

	/** Let go of the picture, when the popup has closed. */
	release(): void {
		if (this.#shown) URL.revokeObjectURL(this.#shown);
		this.#shown = '';
	}

	async #load(stop: AbortSignal): Promise<void> {
		// AbortSignal.any would do this, but Safari has it only from 17.4.
		const request = new AbortController();
		const cancel = (): void => request.abort();
		stop.addEventListener('abort', cancel);
		const limit = setTimeout(cancel, FETCH_TIMEOUT_MS);
		try {
			await this.#read(request.signal, stop);
		} finally {
			clearTimeout(limit);
			stop.removeEventListener('abort', cancel);
		}
	}

	async #read(signal: AbortSignal, stop: AbortSignal): Promise<void> {
		const reply = await this.#use.fetcher(this.#url, {
			cache: 'no-cache', credentials: 'omit', referrerPolicy: 'no-referrer', signal
		});
		if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
		const stamp = reply.headers.get('last-modified');
		if (stamp && stamp === this.#stamp) {
			await reply.body?.cancel();
			return;
		}
		const file = await reply.blob();
		const card = this.#mayBeCard
			&& isUnavailableCard(await this.#use.readPixels(file), SAMPLE.width);
		if (stop.aborted) return;
		this.#stamp = stamp;
		this.#down = card;
		// A card's time is when it was made, and the last picture keeps its own.
		if (card) return;
		const takenAt = Date.parse(stamp ?? '');
		this.#takenAt = Number.isNaN(takenAt) ? null : takenAt;
		this.#show(file);
	}

	#show(file: Blob): void {
		const before = this.#shown;
		this.#shown = URL.createObjectURL(file);
		if (this.#image) {
			this.#image.src = this.#shown;
			this.#image.hidden = false;
		}
		if (before) URL.revokeObjectURL(before);
	}

	#describe(reached: boolean): void {
		if (this.#link) this.#link.hidden = !this.#shown;
		if (!this.#status) return;
		const time = this.#shown && this.#takenAt !== null
			? pictureTime(this.#takenAt, this.#use.now()) : '';
		const trouble = this.#down ? 'camera unavailable'
			: !reached ? (this.#shown ? 'no newer picture' : 'no picture') : '';
		this.#status.textContent = [time, trouble].filter(Boolean).join(' · ');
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
	const use = { fetcher: fetch, now: Date.now, repeat: whileVisible, readPixels, ...options };
	const boxes = [...popup.querySelectorAll('[data-camera]')];
	const frames = site.views.flatMap((view, i) =>
		(boxes[i] ? [new CameraFrame(boxes[i], view.url, site.owner === 'Caltrans', use)] : []));
	const stop = new AbortController();
	const refresh = (): void => {
		for (const frame of frames) void frame.refresh(stop.signal);
	};
	refresh();
	const end = use.repeat(refresh, REFRESH_MS);
	return () => {
		end();
		stop.abort();
		for (const frame of frames) frame.release();
	};
}
