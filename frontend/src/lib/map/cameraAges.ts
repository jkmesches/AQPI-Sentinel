/**
 * How old the cameras' newest pictures are, for the shade of their markers.
 */
import { askPicture, BROWSER, type PictureTools } from './cameraPicture';
import { hasCards, type CameraSite, type CameraView } from './cameras';

/** How new a place's best picture is. */
export type CameraAge = 'new' | 'today' | 'old';

// USGS's slowest cameras send a picture an hour, some minutes late.
const NEW_MS = 90 * 60_000;
const TODAY_MS = 24 * 3_600_000;

/** What is known of one camera. */
interface Known {
	stamp: string | null;
	takenAt: number | null;
	down: boolean;
}

/** How a round of questions is asked. */
export interface RoundOptions {
	/** Whether to ask only the cameras that didn't answer the last time. */
	failedOnly?: boolean;
	/** Called after each camera's answer, and after each failure. */
	onAnswer?: () => void;
}

/**
 * Tell how new a picture is.
 *
 * @param takenAt When it was taken, in milliseconds since the epoch, or null if unknown.
 * @param now The current time.
 * @returns `new` under 90 minutes, `today` under 24 hours, and `old` for the rest.
 */
export function ageOf(takenAt: number | null, now: number): CameraAge {
	if (takenAt === null) return 'old';
	const age = now - takenAt;
	return age < NEW_MS ? 'new' : age < TODAY_MS ? 'today' : 'old';
}

/** Keeps the age of each camera's newest picture. */
export class CameraAges {
	readonly #tools: PictureTools;
	readonly #known = new Map<string, Known>();
	/** How often in a row a camera didn't answer. One that did isn't here. */
	readonly #misses = new Map<string, number>();

	/**
	 * @param tools What to use of the browser.
	 */
	constructor(tools: PictureTools = BROWSER) {
		this.#tools = tools;
	}

	/** Whether a camera didn't answer the last time. */
	get someFailed(): boolean {
		return this.#misses.size > 0;
	}

	/**
	 * Ask the cameras how new their pictures are.
	 *
	 * One that can't be reached keeps what was known of it. USGS refuses a page
	 * of another site that asks for a picture's headers alone, so its cameras
	 * are asked for their small copy. Caltrans has none.
	 *
	 * @param sites The places.
	 * @param options Which cameras to ask, and who hears of each answer.
	 */
	async refresh(
		sites: readonly CameraSite[], { failedOnly = false, onAnswer }: RoundOptions = {}
	): Promise<void> {
		const asked = sites.flatMap((site) => site.views
			.filter((view) => !failedOnly || this.#misses.has(view.id))
			.map(async (view) => {
				await this.#ask(view, hasCards(site));
				onAnswer?.();
			}));
		await Promise.all(asked);
	}

	/**
	 * Tell how new a place's newest picture is.
	 *
	 * @param site The place.
	 * @param now The current time, in milliseconds since the epoch.
	 * @returns Its age. It isn't `old` while one of its cameras hasn't been heard of, and
	 *     is `today` then, between the others.
	 */
	of(site: CameraSite, now: number): CameraAge {
		const known = site.views.flatMap((view) => this.#known.get(view.id) ?? []);
		const times = known.flatMap((k) => (k.down || k.takenAt === null ? [] : [k.takenAt]));
		const age = ageOf(times.length > 0 ? Math.max(...times) : null, now);
		return age === 'old' && known.length < site.views.length ? 'today' : age;
	}

	async #ask(view: CameraView, mayBeCard: boolean): Promise<void> {
		const before = this.#known.get(view.id);
		const stop = new AbortController().signal; // never, apart from the request's own limit
		try {
			const answer = await askPicture(
				{ url: view.thumb ?? view.url, mayBeCard, known: before?.stamp, stop }, this.#tools);
			this.#misses.delete(view.id);
			if (!answer) return;
			this.#known.set(view.id,
				{ stamp: answer.stamp, takenAt: answer.takenAt, down: answer.card });
		} catch (e) {
			console.warn('camera: no answer from', view.url, e);
			const misses = (this.#misses.get(view.id) ?? 0) + 1;
			this.#misses.set(view.id, misses);
			// One miss can be a slow line.
			if (!before && misses > 1) {
				this.#known.set(view.id, { stamp: null, takenAt: null, down: true });
			}
		}
	}
}
