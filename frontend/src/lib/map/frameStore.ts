/**
 * The frames the map has loaded, and the ones it will want next.
 *
 * Playback stutters when a frame is fetched at the moment it is due. The
 * store is told which frames are coming, nearest first, and downloads them
 * ahead. Downloaded files are small and are all kept. Decoded pictures are
 * up to 21 MB each, so only the nearest ones are kept decoded.
 *
 * A frame is known by its key, which must change when its picture does.
 *
 * The browser's fetch and decode come in from outside, so a runner can test
 * the order and the limits without either.
 */

/** One frame: what identifies its picture, and where to get it. */
export interface FrameRef {
	key: string;
	url: string;
}

/** A decoded picture. An `ImageBitmap` is one. */
export interface Picture {
	readonly width: number;
	readonly height: number;
	close(): void;
}

/** A frame ready to draw, with the file it came from. */
export interface LoadedFrame<P extends Picture> {
	key: string;
	picture: P;
	file: Blob;
}

/** How the store reaches the browser. */
export interface FrameSource<P extends Picture> {
	fetchFile: (url: string, signal: AbortSignal) => Promise<Blob>;
	decode: (file: Blob) => Promise<P>;
	/** Milliseconds from any fixed start. */
	now: () => number;
}

/** The store's limits. */
export interface FrameLimits {
	/** Bytes of downloaded files to keep. */
	fileBytes: number;
	/** Bytes of decoded pictures to keep, at 4 bytes a pixel. */
	pictureBytes: number;
	/** Downloads to run at once for frames that are not needed yet. */
	aheadDownloads: number;
	/** How long a frame that failed is left alone before it is fetched ahead again. */
	retryMs: number;
}

/** Limits for a desktop browser. */
export const DESKTOP_LIMITS: FrameLimits = {
	fileBytes: 192_000_000,
	pictureBytes: 256_000_000,
	// Enough to fill the line with 1 MB composites. More at once would share
	// it, and the frame due next would arrive later.
	aheadDownloads: 3,
	retryMs: 30_000
};

/** Limits for a phone, whose browser ends a page that holds too much. */
export const PHONE_LIMITS: FrameLimits = {
	fileBytes: 64_000_000,
	pictureBytes: 80_000_000,
	aheadDownloads: 2,
	retryMs: 30_000
};

interface Download {
	promise: Promise<Blob>;
	abort: AbortController;
}

/** What one place on the map shows now, and what it is about to show. */
interface Slot {
	shown: string | null;
	next: string | null;
}

const pictureSize = (p: Picture): number => p.width * p.height * 4;

/** Holds the map's frames and loads the coming ones ahead. */
export class FrameStore<P extends Picture> {
	private readonly source: FrameSource<P>;
	private readonly limits: FrameLimits;
	/** Oldest use first, which is a Map's own order when a used entry is put back. */
	private readonly files = new Map<string, Blob>();
	private readonly pictures = new Map<string, P>();
	private readonly downloads = new Map<string, Download>();
	private readonly decodes = new Map<string, Promise<P>>();
	/** Bytes of each planned frame's file and picture, once seen. */
	private readonly fileSizes = new Map<string, number>();
	private readonly pictureSizes = new Map<string, number>();
	private readonly failedAt = new Map<string, number>();
	private readonly slots = new Map<string, Slot>();
	/** How many callers of `load` wait for each frame. */
	private readonly callers = new Map<string, number>();
	private readonly plans = new Map<string, readonly FrameRef[]>();
	/** Each planned frame's place in line, 0 being the most urgent. */
	private rank = new Map<string, number>();
	private line: FrameRef[] = [];
	private fileTotal = 0;
	private pictureTotal = 0;
	private waiting = 0;
	private readonly listeners = new Set<() => void>();

	/**
	 * @param source The browser's fetch, decode and clock.
	 * @param limits How much to hold and to download at once.
	 */
	constructor(source: FrameSource<P>, limits: FrameLimits = DESKTOP_LIMITS) {
		this.source = source;
		this.limits = limits;
	}

	/** Bytes held, for a test and for the debug probe. */
	get held(): { files: number; fileBytes: number; pictures: number; pictureBytes: number } {
		return {
			files: this.files.size, fileBytes: this.fileTotal,
			pictures: this.pictures.size, pictureBytes: this.pictureTotal
		};
	}

	/**
	 * Call back whenever a frame arrives or is dropped.
	 *
	 * @param fn The callback.
	 * @returns A function that ends the subscription.
	 */
	onChange(fn: () => void): () => void {
		this.listeners.add(fn);
		return () => { this.listeners.delete(fn); };
	}

	/**
	 * Whether a frame is downloaded, so that showing it needs no network.
	 *
	 * @param key The frame's key.
	 * @returns True when its file is held.
	 */
	has(key: string): boolean {
		return this.files.has(key);
	}

	/**
	 * Whether a step can be shown with what is here.
	 *
	 * A layer whose frame failed is shown without, so it doesn't count
	 * against the step, unless it is the one the step is about.
	 *
	 * @param refs The step's frames, the one it is about first.
	 * @param needsFirst Whether the step is no use without its first frame.
	 * @returns True when nothing is left to wait for and there is a picture.
	 */
	covers(refs: readonly FrameRef[], needsFirst: boolean): boolean {
		if (needsFirst && refs.length > 0 && !this.has(refs[0].key)) return false;
		return refs.some((r) => this.has(r.key))
			&& refs.every((r) => this.has(r.key) || this.recentlyFailed(r.key));
	}

	/**
	 * Load a frame that is about to be shown, ahead of everything planned.
	 *
	 * The picture stays decoded until the slot asks for another frame or is
	 * released, so the caller can wait for the other layers before it draws.
	 *
	 * @param slot The place on the map, such as one pane's composite.
	 * @param ref The frame.
	 * @returns The decoded frame.
	 * @throws When the download or the decode fails, or when the slot moves on
	 *     to another frame first and nothing else wants this one.
	 */
	async request(slot: string, ref: FrameRef): Promise<LoadedFrame<P>> {
		this.slot(slot).next = ref.key;
		this.stopUnwanted();
		return this.bring(ref);
	}

	/**
	 * Load a frame without keeping a place for it.
	 *
	 * @param ref The frame.
	 * @param signal Says that the caller has stopped waiting.
	 * @returns The decoded frame.
	 * @throws When the download or the decode fails.
	 */
	async load(ref: FrameRef, signal?: AbortSignal): Promise<LoadedFrame<P>> {
		this.callers.set(ref.key, (this.callers.get(ref.key) ?? 0) + 1);
		let waits = true;
		const leave = () => {
			if (!waits) return;
			waits = false;
			const left = (this.callers.get(ref.key) ?? 1) - 1;
			if (left > 0) this.callers.set(ref.key, left);
			else this.callers.delete(ref.key);
			this.stopUnwanted();
		};
		signal?.addEventListener('abort', leave, { once: true });
		try {
			return await this.bring(ref);
		} finally {
			signal?.removeEventListener('abort', leave);
			leave();
		}
	}

	/** Download and decode a frame ahead of everything planned. */
	private async bring(ref: FrameRef): Promise<LoadedFrame<P>> {
		this.waiting++;
		try {
			const file = await this.file(ref);
			const picture = await this.picture(ref.key, file);
			return { key: ref.key, picture, file };
		} finally {
			this.waiting--;
			this.pump();
		}
	}

	/**
	 * Say that a slot now shows a frame, which lets go of its last one.
	 *
	 * @param slot The place on the map.
	 * @param key The frame it shows.
	 */
	show(slot: string, key: string): void {
		const s = this.slot(slot);
		s.shown = key;
		if (s.next === key) s.next = null;
		this.trimPictures();
	}

	/**
	 * Say that a slot goes on showing what it shows, whatever it asked for last.
	 *
	 * @param slot The place on the map.
	 */
	stay(slot: string): void {
		const s = this.slots.get(slot);
		if (!s || s.next === null) return;
		s.next = null;
		this.stopUnwanted();
		this.trimPictures();
	}

	/**
	 * Say that a slot shows nothing anymore.
	 *
	 * @param slot The place on the map.
	 */
	release(slot: string): void {
		this.slots.delete(slot);
		this.stopUnwanted();
		this.trimPictures();
	}

	/**
	 * Say which frames one map will want, soonest first.
	 *
	 * Replaces what that map planned before. A download that no map plans or
	 * waits for anymore is stopped, so a change of product does not have to
	 * wait behind the last product's loop.
	 *
	 * @param owner The map.
	 * @param refs The frames, soonest first. Empty to plan nothing.
	 */
	plan(owner: string, refs: readonly FrameRef[]): void {
		if (refs.length === 0) this.plans.delete(owner);
		else this.plans.set(owner, refs);
		this.rank = new Map();
		this.line = [];
		// One from each map in turn, so that two maps side by side fill at
		// the same rate.
		const plans = [...this.plans.values()];
		const longest = Math.max(0, ...plans.map((p) => p.length));
		for (let i = 0; i < longest; i++) {
			for (const p of plans) {
				const ref = p[i];
				if (!ref || this.rank.has(ref.key)) continue;
				this.rank.set(ref.key, this.line.length);
				this.line.push(ref);
			}
		}
		this.stopUnwanted();
		this.forgetUnplanned();
		this.pump();
	}

	/** Drop everything, for a page that is going away. */
	clear(): void {
		for (const d of this.downloads.values()) d.abort.abort();
		for (const p of this.pictures.values()) p.close();
		this.files.clear();
		this.pictures.clear();
		this.slots.clear();
		this.plans.clear();
		this.fileSizes.clear();
		this.pictureSizes.clear();
		this.failedAt.clear();
		this.rank.clear();
		this.line = [];
		this.fileTotal = 0;
		this.pictureTotal = 0;
		this.changed();
	}

	/**
	 * Stop each download that no map plans and nobody waits for.
	 *
	 * A map that went away would otherwise leave a hung one behind, and the
	 * next map to want that frame would wait for it as well.
	 */
	private stopUnwanted(): void {
		const next = new Set([...this.slots.values()].map((s) => s.next));
		for (const [key, d] of this.downloads) {
			if (!this.rank.has(key) && !next.has(key) && !this.callers.has(key)) d.abort.abort();
		}
	}

	/** Drop the notes on frames that are neither planned nor held, so they don't add up. */
	private forgetUnplanned(): void {
		for (const key of this.fileSizes.keys()) {
			if (!this.rank.has(key) && !this.files.has(key)) this.fileSizes.delete(key);
		}
		for (const key of this.pictureSizes.keys()) {
			if (!this.rank.has(key) && !this.pictures.has(key)) this.pictureSizes.delete(key);
		}
		for (const key of this.failedAt.keys()) {
			if (!this.rank.has(key)) this.failedAt.delete(key);
		}
	}

	private slot(name: string): Slot {
		let s = this.slots.get(name);
		if (!s) {
			s = { shown: null, next: null };
			this.slots.set(name, s);
		}
		return s;
	}

	private changed(): void {
		for (const fn of this.listeners) fn();
	}

	/** The frame's file, from memory, from a download underway or from a new one. */
	private file(ref: FrameRef): Promise<Blob> {
		const held = this.files.get(ref.key);
		if (held) {
			this.files.delete(ref.key);
			this.files.set(ref.key, held);
			return Promise.resolve(held);
		}
		const underway = this.downloads.get(ref.key);
		if (underway && !underway.abort.signal.aborted) return underway.promise;
		const abort = new AbortController();
		const promise = this.source.fetchFile(ref.url, abort.signal).then(
			(file) => {
				this.ended(ref.key, abort);
				if (!abort.signal.aborted) this.keepFile(ref.key, file);
				return file;
			},
			(e: unknown) => {
				this.ended(ref.key, abort);
				if (!abort.signal.aborted) {
					this.failedAt.set(ref.key, this.source.now());
					this.changed();
				}
				throw e;
			});
		this.downloads.set(ref.key, { promise, abort });
		return promise;
	}

	/** Forget a download, unless a newer one has taken its key. */
	private ended(key: string, abort: AbortController): void {
		if (this.downloads.get(key)?.abort === abort) this.downloads.delete(key);
	}

	private keepFile(key: string, file: Blob): void {
		const old = this.files.get(key);
		if (old) this.fileTotal -= old.size;
		this.files.delete(key);
		this.files.set(key, file);
		this.fileTotal += file.size;
		this.fileSizes.set(key, file.size);
		this.failedAt.delete(key);
		this.trimFiles(key);
		this.changed();
	}

	/** The frame decoded, from memory, from a decode underway or from a new one. */
	private picture(key: string, file: Blob): Promise<P> {
		const held = this.pictures.get(key);
		if (held) return Promise.resolve(held);
		const underway = this.decodes.get(key);
		if (underway) return underway;
		const promise = this.source.decode(file).then(
			(picture) => {
				this.decodes.delete(key);
				this.pictures.set(key, picture);
				this.pictureTotal += pictureSize(picture);
				this.pictureSizes.set(key, pictureSize(picture));
				this.trimPictures(key);
				return picture;
			},
			(e: unknown) => {
				this.decodes.delete(key);
				// A file that will not decode is no use to a later request.
				this.dropFile(key);
				this.failedAt.set(key, this.source.now());
				throw e;
			});
		this.decodes.set(key, promise);
		return promise;
	}

	private dropFile(key: string): void {
		const file = this.files.get(key);
		if (!file) return;
		this.files.delete(key);
		this.fileTotal -= file.size;
		this.changed();
	}

	/**
	 * The key to drop first: an unplanned one, else the one needed last.
	 *
	 * @param keys The keys held, oldest use first.
	 * @param keep Keys that may not go.
	 * @returns The key, or null when none may go.
	 */
	private leastUseful(keys: Iterable<string>, keep: ReadonlySet<string>): string | null {
		let worst: string | null = null;
		let worstRank = -1;
		for (const key of keys) {
			if (keep.has(key)) continue;
			const r = this.rank.get(key) ?? Number.POSITIVE_INFINITY;
			// Strictly greater, so among the unplanned the oldest goes first.
			if (r > worstRank) {
				worst = key;
				worstRank = r;
			}
		}
		return worst;
	}

	private trimFiles(justIn: string): void {
		const keep = new Set([justIn]);
		while (this.fileTotal > this.limits.fileBytes) {
			const key = this.leastUseful(this.files.keys(), keep);
			if (key === null) return;
			this.fileTotal -= this.files.get(key)?.size ?? 0;
			this.files.delete(key);
		}
	}

	/** Drop decoded pictures past the limit, but none a slot still needs. */
	private trimPictures(justIn: string | null = null): void {
		const keep = this.slotKeys();
		if (justIn !== null) keep.add(justIn);
		while (this.pictureTotal > this.limits.pictureBytes) {
			const key = this.leastUseful(this.pictures.keys(), keep);
			if (key === null) return;
			const p = this.pictures.get(key);
			this.pictures.delete(key);
			if (p) {
				this.pictureTotal -= pictureSize(p);
				p.close();
			}
		}
	}

	/** The frames on screen and the ones about to be. */
	private slotKeys(): Set<string> {
		const keys = new Set<string>();
		for (const s of this.slots.values()) {
			if (s.shown !== null) keys.add(s.shown);
			if (s.next !== null) keys.add(s.next);
		}
		return keys;
	}

	private recentlyFailed(key: string): boolean {
		const at = this.failedAt.get(key);
		return at !== undefined && this.source.now() - at < this.limits.retryMs;
	}

	/** Start the next downloads and the next decode, if nothing urgent is loading. */
	private pump(): void {
		if (this.waiting > 0) return;
		let room = this.limits.aheadDownloads - this.downloads.size;
		for (const ref of this.fitting(this.fileSizes, this.limits.fileBytes)) {
			if (room <= 0) break;
			if (this.files.has(ref.key) || this.downloads.has(ref.key)
				|| this.recentlyFailed(ref.key)) continue;
			room--;
			this.file(ref).then(
				() => { this.pump(); },
				() => { this.pump(); });
		}
		this.decodeAhead();
	}

	/** Decode the nearest downloaded frame that is not decoded, if there is room for it. */
	private decodeAhead(): void {
		if (this.decodes.size > 0) return;
		for (const ref of this.fitting(this.pictureSizes, this.limits.pictureBytes,
			this.slotKeys())) {
			const file = this.files.get(ref.key);
			if (!file || this.pictures.has(ref.key) || this.recentlyFailed(ref.key)) continue;
			this.picture(ref.key, file).then(
				() => { this.pump(); },
				() => { this.pump(); });
			return;
		}
	}

	/**
	 * The planned frames that fit under a limit together, soonest first.
	 *
	 * Going by what is held at the moment instead would never settle: a frame
	 * dropped to make room leaves room to load it again. So each size is
	 * remembered once it is known, and a frame not seen yet counts as the
	 * average of the others.
	 *
	 * @param sizes The sizes known so far, by key.
	 * @param limit The most they may add up to.
	 * @param kept Frames held whatever their place in line. They take their
	 *     room first and are left out of the answer. One far down the line
	 *     would otherwise push out a near frame, again and again.
	 * @returns The frames worth holding.
	 */
	private fitting(sizes: ReadonlyMap<string, number>, limit: number,
		kept: ReadonlySet<string> = new Set()): FrameRef[] {
		let known = 0;
		let count = 0;
		for (const ref of this.line) {
			const size = sizes.get(ref.key);
			if (size === undefined) continue;
			known += size;
			count++;
		}
		const typical = count > 0 ? known / count : 0;
		const out: FrameRef[] = [];
		let total = 0;
		for (const key of kept) total += sizes.get(key) ?? 0;
		for (const ref of this.line) {
			if (kept.has(ref.key)) continue;
			total += sizes.get(ref.key) ?? typical;
			if (total > limit) break;
			out.push(ref);
		}
		return out;
	}
}

/** The scheme the map's image sources use to take a frame from the store. */
export const FRAME_SCHEME = 'frame';

/**
 * The address an image source gives for a frame in the store.
 *
 * @param key The frame's key.
 * @returns A `frame://` address.
 */
export function frameAddress(key: string): string {
	return `${FRAME_SCHEME}://${key}`;
}

/**
 * The key in a frame's address.
 *
 * @param address What `frameAddress` returned.
 * @returns The key.
 */
export function frameKeyOf(address: string): string {
	return address.slice(FRAME_SCHEME.length + 3);
}

/**
 * How many frames around the one shown are loaded while nothing plays, where
 * the whole loop would cost too much.
 */
export const NEAR_FRAMES = 3;

/**
 * The order to load a loop's frames in.
 *
 * Playing, it is the order they play in. At rest the reader may step either
 * way or press play, so the nearest on both sides come first, and the ends of
 * the loop count as neighbors because playback wraps.
 *
 * @param at The frame shown now.
 * @param total How many frames there are.
 * @param playing Whether the loop is playing.
 * @returns Every index once, soonest first.
 */
export function loadOrder(at: number, total: number, playing: boolean): number[] {
	if (total <= 0) return [];
	const start = at >= 0 && at < total ? at : 0;
	const out = [start];
	for (let d = 1; out.length < total; d++) {
		out.push((start + d) % total);
		const back = (start - d + total) % total;
		if (!playing && out.length < total && back !== out[out.length - 1]) out.push(back);
	}
	return out;
}
