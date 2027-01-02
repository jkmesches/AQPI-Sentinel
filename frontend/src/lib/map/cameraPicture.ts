/**
 * Asking a camera's owner for its newest picture.
 */
import { isUnavailableCard, SAMPLE } from './cameras';

const FETCH_TIMEOUT_MS = 15_000;

/** What a request uses of the browser. Overridable for tests. */
export interface PictureTools {
	fetcher: typeof fetch;
	/** Reads an image file's pixels at the size of `SAMPLE`. */
	readPixels: (file: Blob) => Promise<ArrayLike<number>>;
}

/** What a camera's address gave. */
export interface PictureAnswer {
	/** The header with the picture's time, which tells two pictures apart. */
	stamp: string | null;
	/** When it was taken, in milliseconds since the epoch, if the header says so. */
	takenAt: number | null;
	/** Whether it is the card of a camera that is down. */
	card: boolean;
	file: Blob;
}

/** Which picture to ask for, and how. */
export interface PictureRequest {
	url: string;
	/** Whether the owner sends a card in place of a picture. */
	mayBeCard: boolean;
	/** The `stamp` of the picture the caller has. */
	known?: string | null;
	/** Ends the request early. */
	stop: AbortSignal;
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

/** The browser's own. Called as a method of this object, a bare `fetch` would refuse. */
export const BROWSER: PictureTools = {
	fetcher: (...args) => fetch(...args), // NOLINT(TS010): askPicture passes a signal
	readPixels
};

/** Run a request that ends after a while, or when the caller stops it. */
async function limited<T>(
	stop: AbortSignal, run: (signal: AbortSignal) => Promise<T>
): Promise<T> {
	// AbortSignal.any would do this, but Safari has it only from 17.4.
	const request = new AbortController();
	const cancel = (): void => request.abort();
	stop.addEventListener('abort', cancel);
	const limit = setTimeout(cancel, FETCH_TIMEOUT_MS);
	try {
		return await run(request.signal);
	} finally {
		clearTimeout(limit);
		stop.removeEventListener('abort', cancel);
	}
}

/**
 * Ask for a camera's newest picture.
 *
 * The browser names the picture it has, so the owner answers in a few bytes
 * when there is no newer one.
 *
 * @param request Which picture, and how.
 * @param tools What to use of the browser.
 * @returns The answer, or null when it is the picture the caller has.
 * @raises Error If the owner can't be reached, refuses, or takes too long, or
 *     if what it sent isn't an image.
 */
export async function askPicture(
	{ url, mayBeCard, known = null, stop }: PictureRequest, tools: PictureTools = BROWSER
): Promise<PictureAnswer | null> {
	return limited(stop, async (signal) => {
		const reply = await tools.fetcher(url, {
			cache: 'no-cache', credentials: 'omit', referrerPolicy: 'no-referrer', signal
		});
		if (!reply.ok) throw new Error(`HTTP ${reply.status}`);
		const stamp = reply.headers.get('last-modified');
		if (stamp && stamp === known) {
			await reply.body?.cancel();
			return null;
		}
		const at = Date.parse(stamp ?? '');
		const file = await reply.blob();
		// Also where there are no cards, since this refuses a file that isn't a picture.
		const pixels = await tools.readPixels(file);
		const card = mayBeCard && isUnavailableCard(pixels, SAMPLE.width);
		return { stamp, takenAt: Number.isNaN(at) ? null : at, card, file };
	});
}
