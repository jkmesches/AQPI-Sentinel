/**
 * Playing a camera's live video in its popup.
 *
 * The streams are HLS. Safari plays them itself, and the other browsers need
 * hls.js, which loads only when a video is opened.
 */
import type { LoadPolicy, RetryConfig } from 'hls.js';

import type { Visibility } from '../whileVisible';

/** How long a picture may stand still before the video counts as stuck. */
const STUCK_MS = 30_000;
const LOOK_MS = 5_000;
/** How long after a failure the video is started again. */
export const AGAIN_MS = 30_000;

/** The part of a video element this module uses. */
export type VideoElement = Pick<HTMLVideoElement,
	'src' | 'muted' | 'paused' | 'currentTime' | 'play' | 'load' | 'removeAttribute'
	| 'addEventListener' | 'removeEventListener' | 'canPlayType'>;

/** Loads a stream into a video element. Gives a way to stop, or null if the browser can't. */
export type Player = (
	video: VideoElement, url: string, onFail: () => void
) => Promise<(() => void) | null>;

const HLS_TYPE = 'application/vnd.apple.mpegurl';

/**
 * Try again after any error.
 *
 * Caltrans's server refuses requests at random with a 403, a few seconds at a
 * time (25 of 63 over a minute on 2027-01-02). hls.js gives up on a 403 by itself.
 */
const RETRY: RetryConfig = {
	maxNumRetry: 10, retryDelayMs: 1_500, maxRetryDelayMs: 4_000,
	shouldRetry: (config, tried) => tried < (config?.maxNumRetry ?? 0)
};
const patient = (maxLoadTimeMs: number): LoadPolicy => ({
	default: {
		maxTimeToFirstByteMs: 10_000, maxLoadTimeMs, timeoutRetry: RETRY, errorRetry: RETRY
	}
});

/** Play with hls.js where the browser allows it, and else with the browser's own player. */
export const streamPlayer: Player = async (video, url, onFail) => {
	const { default: Hls } = await import('hls.js/light');
	if (Hls.isSupported()) {
		const hls = new Hls({
			// A camera left open for hours would otherwise keep all it has played.
			backBufferLength: 30,
			manifestLoadPolicy: patient(20_000), playlistLoadPolicy: patient(20_000),
			fragLoadPolicy: patient(60_000)
		});
		hls.on(Hls.Events.ERROR, (_event, data) => { if (data.fatal) onFail(); });
		hls.loadSource(url);
		hls.attachMedia(video as HTMLVideoElement);
		return () => hls.destroy();
	}
	if (!video.canPlayType(HLS_TYPE)) return null;
	video.addEventListener('error', onFail);
	video.src = url;
	return () => {
		video.removeEventListener('error', onFail);
		video.removeAttribute('src');
		video.load();
	};
};

/** `waiting` is a video that plays only once the reader starts it. */
export type VideoState = 'live' | 'waiting' | 'off';

/** What the video is given. Overridable for tests. */
export interface VideoOptions {
	player?: Player;
	page?: Visibility;
}

/**
 * Play a live stream while the page is on screen.
 *
 * It starts again when the page comes back, since a live stream that was left
 * is far behind, and 30 s after it has failed or stood still.
 *
 * @param video The element, which must be muted for a browser to start it by itself.
 * @param url The stream.
 * @param onChange Told when pictures start to move, when they stop, and when the
 *     browser wants the reader to start them.
 * @param options What to use of the browser.
 * @returns A function that stops the video for good.
 */
export function playLive(
	video: VideoElement, url: string, onChange: (state: VideoState) => void,
	{ player = streamPlayer, page = document }: VideoOptions = {}
): () => void {
	let round: { end: () => void } | null = null;
	let again: ReturnType<typeof setTimeout> | undefined;

	const begin = (): void => {
		clearTimeout(again);
		if (round || page.hidden) return;
		let unload: (() => void) | null = null;
		let ended = false;
		let seenAt = Date.now();
		let position = video.currentTime;
		const look = (): void => {
			if (video.paused || video.currentTime !== position) seenAt = Date.now();
			position = video.currentTime;
			if (Date.now() - seenAt >= STUCK_MS) fail();
		};
		const timer = setInterval(look, LOOK_MS);
		const playing = (): void => { if (!ended) onChange('live'); };
		const end = (): void => {
			if (ended) return;
			ended = true;
			clearInterval(timer);
			video.removeEventListener('playing', playing);
			unload?.();
			onChange('off');
		};
		const fail = (): void => {
			if (ended) return;
			end();
			round = null;
			again = setTimeout(begin, AGAIN_MS);
		};
		round = { end };
		video.addEventListener('playing', playing);
		video.muted = true;
		player(video, url, fail).then((stop) => {
			if (ended) stop?.();
			else if (!stop) end(); // The browser can't play it, now or later.
			else {
				unload = stop;
				video.play().catch((e: unknown) => {
					if (ended) return;
					// Where the reader has turned off videos that start by themselves.
					if (e instanceof Error && e.name === 'NotAllowedError') {
						onChange('waiting');
						return;
					}
					console.warn('camera: the video did not start', url, e);
					fail();
				});
			}
		}, (e: unknown) => {
			console.warn('camera: no video player', e);
			fail();
		});
	};
	const stop = (): void => {
		clearTimeout(again);
		round?.end();
		round = null;
	};
	const turn = (): void => { if (page.hidden) stop(); else begin(); };

	page.addEventListener('visibilitychange', turn);
	begin();
	return () => {
		page.removeEventListener('visibilitychange', turn);
		stop();
	};
}
