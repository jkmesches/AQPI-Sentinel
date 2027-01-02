/**
 * Reading pixels back out of the overlay frame that is on screen.
 *
 * The frame is drawn to an offscreen canvas the first time it is sampled, and
 * read one pixel at a time on pointer move. Most frames of a loop play with no
 * cursor on the map, so drawing each one as it swapped was wasted work on the
 * thread that has to paint the next.
 *
 * The geometry is in `./readout` and the color lookup in `./ramps/invert`.
 * This holds only the part that cannot be pure, which is the canvas.
 *
 * The frames come from `./frameStore`, which fetches their bytes, so the
 * canvas is never tainted. A canvas that refuses a read throws, and `at`
 * reports that as no reading rather than letting it escape into a pointer
 * handler.
 *
 * A 2D canvas stores color premultiplied by alpha, so a partly transparent
 * pixel comes back rounded: by up to 29, 75 and 41 summed channel units at
 * the faintest edges of one comp_ref frame in Chromium, Firefox and WebKit.
 * A fully opaque pixel came back unchanged in all three. So a partly
 * transparent sample reads the file's own bytes instead, through WebGL
 * with premultiplication off, which returned every byte of that frame
 * unchanged in all three engines. That read decodes the file again and takes
 * a moment, so the canvas answers until it is done, and for good when it
 * fails. `exact` says whether the last sample was the file's own.
 */

/** One pixel, as the canvas stores it. */
export type Rgba = [number, number, number, number];

/** One decoded frame, as a sampler takes it. */
export interface SampledFrame {
	readonly image: CanvasImageSource;
	readonly width: number;
	readonly height: number;
	/** Reads the file's own RGBA bytes, or null where it cannot. */
	readonly readExact?: () => Promise<Uint8Array | null>;
}

/**
 * The WebGL context exact reads go through, made on first use and shared.
 *
 * Module state, because a page gets few WebGL contexts and Chromium drops
 * the oldest past 16. The map holds one of its own, and a context per held
 * frame would put it at risk.
 */
let readContext: WebGLRenderingContext | null | undefined;

/**
 * The shared context, or null where WebGL is unavailable.
 *
 * A lost context is dropped and a new one made on a fresh canvas, since a
 * lost one answers every call with nothing until the browser restores it,
 * which it does only for a page that asked.
 *
 * @returns The context.
 */
function readGl(): WebGLRenderingContext | null {
	if (readContext?.isContextLost()) readContext = undefined;
	if (readContext === undefined) {
		try {
			const canvas = typeof document !== 'undefined'
				? document.createElement('canvas')
				: typeof OffscreenCanvas !== 'undefined' ? new OffscreenCanvas(1, 1) : null;
			const gl = canvas?.getContext('webgl', {
				premultipliedAlpha: false, antialias: false, depth: false, stencil: false
			});
			readContext = typeof WebGLRenderingContext !== 'undefined'
				&& gl instanceof WebGLRenderingContext ? gl : null;
		} catch {
			readContext = null;
		}
	}
	return readContext;
}

/**
 * A frame's own bytes, read through WebGL with premultiplication off.
 *
 * @param img The decoded frame.
 * @returns Its RGBA bytes, top row first, or null when WebGL is missing or
 *     lost, the frame is larger than a texture may be, or any step fails.
 */
export function readExactBytes(img: HTMLImageElement): Uint8Array | null {
	const gl = readGl();
	if (!gl) return null;
	const w = img.naturalWidth;
	const h = img.naturalHeight;
	const max = gl.getParameter(gl.MAX_TEXTURE_SIZE) as number;
	if (w > max || h > max) return null;
	const texture = gl.createTexture();
	const framebuffer = gl.createFramebuffer();
	try {
		gl.bindTexture(gl.TEXTURE_2D, texture);
		gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);
		gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
		gl.pixelStorei(gl.UNPACK_FLIP_Y_WEBGL, false);
		gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE,
			img as TexImageSource);
		gl.bindFramebuffer(gl.FRAMEBUFFER, framebuffer);
		gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0,
			gl.TEXTURE_2D, texture, 0);
		if (gl.checkFramebufferStatus(gl.FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) {
			return null;
		}
		const out = new Uint8Array(w * h * 4);
		gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, out);
		return gl.getError() === gl.NO_ERROR ? out : null;
	} catch {
		// A tainted or undecodable frame throws on upload. The canvas
		// path answers instead.
		return null;
	} finally {
		gl.bindFramebuffer(gl.FRAMEBUFFER, null);
		gl.deleteFramebuffer(framebuffer);
		gl.deleteTexture(texture);
	}
}

/**
 * A frame file's own bytes.
 *
 * The map's picture of the frame has its colors multiplied by alpha already,
 * so the file is decoded once more without that. It goes through an image
 * element, because WebKit multiplies an ImageBitmap's colors even when asked
 * not to. Measured on 2027-01-01, its bytes were then off by up to 252.
 *
 * @param file The frame as downloaded.
 * @returns Its RGBA bytes, top row first, or null when any step fails.
 */
export async function readExactFile(file: Blob): Promise<Uint8Array | null> {
	const url = URL.createObjectURL(file);
	try {
		const img = new Image();
		img.src = url;
		await img.decode();
		return readExactBytes(img);
	} catch {
		// The canvas path answers instead.
		return null;
	} finally {
		URL.revokeObjectURL(url);
	}
}

/** The 2D canvas operations a sampler uses, so a test can stand in for one. */
export interface SamplerCanvas {
	width: number;
	height: number;
	getContext(id: '2d'): CanvasRenderingContext2D | null;
}

/**
 * Holds the current frame's pixels for the cursor readout.
 *
 * One canvas for the life of the map, resized when a frame of a different
 * size arrives, because allocating a canvas per frame churns memory during
 * playback.
 *
 * The exact bytes are asked for the first time a partly transparent pixel of
 * a frame is sampled, since most of a frame is opaque and they take as much
 * memory as the picture, 21 MB for a 1801 by 2872 water frame.
 */
export class FrameSampler {
	private canvas: SamplerCanvas | null = null;
	private ctx: CanvasRenderingContext2D | null = null;
	private held: SampledFrame | null = null;
	/** Whether the held frame is on the canvas yet. */
	private drawn = false;
	/** Whether its own bytes have been asked for. */
	private asked = false;
	/** Its own bytes, once read, or null where they could not be. */
	private bytes: Uint8Array | null = null;
	/** Whether the pixel `at` returned last was the file's own. */
	private lastExact = false;
	private readonly make: () => SamplerCanvas;
	private readonly onExact: () => void;

	/**
	 * @param onExact Called when a frame's own bytes arrive, so that a
	 *     reading taken from the canvas can be taken again.
	 * @param make Builds a canvas. Defaults to a detached document canvas,
	 *     and is injectable so a runner can supply one.
	 */
	constructor(onExact: () => void = () => undefined, make?: () => SamplerCanvas) {
		this.onExact = onExact;
		this.make = make ?? ((): SamplerCanvas => document.createElement('canvas'));
	}

	/**
	 * Whether the pixel `at` returned last was the file's own.
	 *
	 * False before any sample, and for a partly transparent pixel when the
	 * exact read failed and the canvas, which rounds it, answered instead.
	 */
	get exact(): boolean {
		return this.lastExact;
	}

	/** The current frame's size in pixels, or null when nothing is held. */
	get size(): { width: number; height: number } | null {
		return this.held ? { width: this.held.width, height: this.held.height } : null;
	}

	/**
	 * The frame itself, for a caller that has to draw it rather than
	 * read one pixel of it.
	 *
	 * The elevated sheet uploads this as a GL texture. Taking it from
	 * here rather than fetching the image again means the sheet draws
	 * exactly the frame the readout is reporting, so a value and the
	 * pixel it came from can never be one step apart.
	 *
	 * @returns The canvas holding the frame, or null when none is held.
	 */
	get frame(): TexImageSource | null {
		if (!this.paint()) return null;
		// Narrowed rather than cast, because a test runner supplies a
		// stub canvas that holds pixels and is not a DOM object, and GL
		// cannot upload one of those. The map always has a real canvas
		// here, so this returns null only under a runner, where nothing
		// is drawing anyway.
		const held: unknown = this.canvas;
		if (typeof HTMLCanvasElement !== 'undefined'
			&& held instanceof HTMLCanvasElement) return held;
		if (typeof OffscreenCanvas !== 'undefined'
			&& held instanceof OffscreenCanvas) return held;
		return null;
	}

	/**
	 * Take a frame, replacing whatever was held.
	 *
	 * @param frame The decoded frame. Its image must stay open while held.
	 * @returns True when there is a frame to sample.
	 */
	hold(frame: SampledFrame | null): boolean {
		this.clear();
		if (!frame || !(frame.width > 0) || !(frame.height > 0)) return false;
		this.held = frame;
		return true;
	}

	/** Forget the current frame, so nothing reads back until another is held. */
	clear(): void {
		this.held = null;
		this.drawn = false;
		this.asked = false;
		this.bytes = null;
		this.lastExact = false;
	}

	/**
	 * Put the held frame on the canvas, unless it is there already.
	 *
	 * @returns True when the canvas shows the held frame.
	 */
	private paint(): boolean {
		const frame = this.held;
		if (!frame) return false;
		if (this.drawn) return true;
		try {
			if (!this.canvas) {
				this.canvas = this.make();
				this.ctx = this.canvas.getContext('2d');
			}
			if (this.ctx) {
				if (this.canvas.width !== frame.width || this.canvas.height !== frame.height) {
					this.canvas.width = frame.width;
					this.canvas.height = frame.height;
				}
				this.ctx.clearRect(0, 0, frame.width, frame.height);
				this.ctx.drawImage(frame.image, 0, 0);
				this.drawn = true;
			}
		} catch {
			this.drawn = false;
		}
		// A frame that cannot be drawn leaves no stale pixels behind. A
		// readout off the previous frame would be a number from a different
		// minute.
		if (!this.drawn) this.clear();
		return this.drawn;
	}

	/** Ask for the held frame's own bytes, unless that has been done. */
	private askExact(): void {
		const frame = this.held;
		if (!frame?.readExact || this.asked) return;
		this.asked = true;
		frame.readExact().then(
			(got) => {
				if (this.held !== frame || got?.length !== frame.width * frame.height * 4) return;
				this.bytes = got;
				this.onExact();
			},
			() => undefined);
	}

	/**
	 * The pixel at one position, or null when there is nothing to read.
	 *
	 * @param x Column, from the left.
	 * @param y Row, from the top.
	 * @returns The channels, or null when no frame is held, the position is
	 *     outside it, or the canvas refuses the read.
	 */
	at(x: number, y: number): Rgba | null {
		this.lastExact = false;
		const size = this.size;
		if (!size || !Number.isInteger(x) || !Number.isInteger(y)) return null;
		if (x < 0 || y < 0 || x >= size.width || y >= size.height) return null;
		if (!this.bytes) {
			if (!this.paint() || !this.ctx) return null;
			let pixel: Rgba;
			try {
				const d = this.ctx.getImageData(x, y, 1, 1).data;
				pixel = [d[0], d[1], d[2], d[3]];
			} catch {
				return null;
			}
			// The canvas rounds only a partly transparent pixel.
			if (pixel[3] === 255 || pixel[3] === 0) {
				this.lastExact = true;
				return pixel;
			}
			this.askExact();
			return pixel;
		}
		const i = (y * size.width + x) * 4;
		this.lastExact = true;
		return [this.bytes[i], this.bytes[i + 1], this.bytes[i + 2], this.bytes[i + 3]];
	}
}
