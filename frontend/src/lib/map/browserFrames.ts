/**
 * The page's one frame store, and how the map's image sources read from it.
 *
 * One store for the page, so that two panes on the same product share each
 * download. The order and the limits are in `./frameStore`; this holds the
 * part that needs a browser.
 */
import maplibregl from 'maplibre-gl';
import {
	DESKTOP_LIMITS, FRAME_SCHEME, FrameStore, PHONE_LIMITS, frameAddress, frameKeyOf,
	type FrameRef, type FrameSource, type LoadedFrame
} from './frameStore';
import { readExactFile, type SampledFrame } from './sampler';

/**
 * The picture formats to ask the server for.
 *
 * The server sends lossless WebP where it has one. Read back on 2027-01-01,
 * every painted pixel was the same as from the PNG in Chromium, Firefox and
 * WebKit, which the cursor readout depends on.
 */
const ACCEPT = 'image/webp,image/png,*/*;q=0.5';

/** A download that takes longer is given up, so it cannot hold up the loop. */
const DOWNLOAD_TIMEOUT_MS = 20_000;

/** Below this many GB, a device gets the phone's limits. */
const SMALL_MEMORY_GB = 4;

/**
 * Download one frame.
 *
 * @param url Where it is.
 * @param signal Stops the download.
 * @returns Its file.
 * @throws When the server answers with anything but a picture.
 */
async function fetchFile(url: string, signal: AbortSignal): Promise<Blob> {
	const late = new AbortController();
	const stop = () => { late.abort(signal.reason); };
	const timer = setTimeout(() => { late.abort(new Error('the frame took too long')); },
		DOWNLOAD_TIMEOUT_MS);
	signal.addEventListener('abort', stop, { once: true });
	try {
		const r = await fetch(url, { signal: late.signal, headers: { accept: ACCEPT } });
		if (!r.ok) throw new Error(`HTTP ${r.status}`);
		const file = await r.blob();
		if (!file.type.startsWith('image/')) throw new Error(`not a picture: ${file.type}`);
		return file;
	} finally {
		clearTimeout(timer);
		signal.removeEventListener('abort', stop);
	}
}

const source: FrameSource<ImageBitmap> = {
	fetchFile,
	decode: (file) => createImageBitmap(file),
	now: () => performance.now()
};

let store: FrameStore<ImageBitmap> | null = null;

/** Where each frame came from, for a source that asks for one that was dropped. */
const urls = new Map<string, string>();
const MAX_URLS = 2_000;

/** The page's frame store, made and joined to MapLibre on first use. */
export function frameStore(): FrameStore<ImageBitmap> {
	if (store) return store;
	const memory = (navigator as { deviceMemory?: number }).deviceMemory;
	const small = window.matchMedia('(pointer: coarse)').matches
		|| (memory !== undefined && memory < SMALL_MEMORY_GB);
	const made = new FrameStore<ImageBitmap>(source, small ? PHONE_LIMITS : DESKTOP_LIMITS);
	maplibregl.addProtocol(FRAME_SCHEME, async (request, abort) => {
		const key = frameKeyOf(request.url);
		const url = urls.get(key);
		if (url === undefined) throw new Error(`no such frame: ${key}`);
		return { data: (await made.load({ key, url }, abort.signal)).picture };
	});
	// A frame waits in MapLibre's one line for images behind the basemap's own
	// tiles, and the default 16 places fill up during a pan.
	maplibregl.setMaxParallelImageRequests(32);
	store = made;
	return made;
}

/**
 * The address to give an image source for a frame.
 *
 * @param ref The frame.
 * @returns An address only this page's maps can read.
 */
export function sourceUrl(ref: FrameRef): string {
	urls.delete(ref.key);
	urls.set(ref.key, ref.url);
	if (urls.size > MAX_URLS) {
		const oldest = urls.keys().next().value;
		if (oldest !== undefined) urls.delete(oldest);
	}
	return frameAddress(ref.key);
}

/**
 * A loaded frame in the form the cursor readout samples.
 *
 * @param frame The frame.
 * @returns The same picture, with a way to read the file's own colors.
 */
export function sampled(frame: LoadedFrame<ImageBitmap>): SampledFrame {
	return {
		image: frame.picture, width: frame.picture.width, height: frame.picture.height,
		readExact: () => readExactFile(frame.file)
	};
}
