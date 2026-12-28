/**
 * Which units a product can be shown in, and which images show them.
 *
 * Six of AQPI's products have a second unit. The three forecast products
 * publish images in both. The three radar rain products publish inches only
 * since 2026-09-30, when their millimeter images were dropped on purpose, so
 * their millimeters are read off the inch images and converted. The old
 * millimeter images are still on disk and look exactly like current ones,
 * so the backend says where each unit comes from and `imageUnit` decides
 * what to request.
 *
 * A unit can also be recorded stale, and the notes here are the only warning
 * for one. The stale-composite banner reads the backend's L1 verdict for the
 * product, and the L1 checks read the canonical unit by design, so it stays
 * quiet while a stale alternate unit fills the screen. MapView puts the note
 * on the map as well as on the control, since the layers panel collapses and
 * the map is what the reader is looking at.
 */

/** What `/api/version` sends per product. */
export interface ProductUnits {
	/** The labels, canonical first. */
	units: readonly string[];
	/**
	 * Label to "live", "stale:YYYY-MM-DD", or "converted:UNIT" for a unit
	 * shown from another unit's images.
	 */
	state: Readonly<Record<string, string>>;
}

/** The whole table, by product id. */
export type UnitTable = Readonly<Record<string, ProductUnits>>;

/** One entry in the unit control. */
export interface UnitChoice {
	/** The label the reader picks. */
	key: string;
	/** Whether the images it is shown from were current when last read. */
	live: boolean;
	/** The date those images stopped, when they are not live. */
	since: string | null;
	/** The unit whose images are converted for this one, or null. */
	from: string | null;
}

const CONVERTED = 'converted:';
const STALE = 'stale:';

/**
 * The units one product offers.
 *
 * A product with fewer than two is not a choice, so it comes back empty and
 * the caller shows no control at all. Showing a single-option toggle
 * suggests there is something to pick.
 *
 * @param table The table from /api/version, or null before it arrives.
 * @param product The product id.
 * @returns The choices, canonical first, or an empty list.
 */
export function unitChoices(
	table: UnitTable | null,
	product: string
): UnitChoice[] {
	const entry = table?.[product];
	if (!entry || entry.units.length < 2) return [];
	return entry.units.map((key) => {
		const own = entry.state[key] ?? '';
		const named = own.startsWith(CONVERTED) ? own.slice(CONVERTED.length) : null;
		// A source the product doesn't have can't be requested, so the unit
		// falls through to "not published".
		const from = named !== null && entry.units.includes(named) ? named : null;
		// A converted unit is as current as the images it is read from.
		const state = from === null ? own : entry.state[from] ?? '';
		return {
			key,
			live: state === 'live',
			since: state.startsWith(STALE) ? state.slice(STALE.length) : null,
			from
		};
	});
}

/**
 * The unit to show a product in when nothing has been chosen.
 *
 * The canonical one, which is the first and is what the L1 checks read.
 * Null for a product with no choice, which leaves the parameter off the
 * request entirely.
 *
 * @param choices What the product offers.
 * @returns A label, or null.
 */
export function defaultUnit(choices: readonly UnitChoice[]): string | null {
	return choices.length > 0 ? choices[0].key : null;
}

/**
 * The unit whose steps and images to request for the one on screen.
 *
 * @param choices What the product offers.
 * @param unit The selected label, or null.
 * @returns The label the API takes, or null for the canonical images, which
 *     is also the answer for a unit the product doesn't have.
 */
export function imageUnit(
	choices: readonly UnitChoice[],
	unit: string | null
): string | null {
	const choice = choices.find((c) => c.key === unit);
	return choice ? choice.from ?? choice.key : null;
}

/**
 * What to say beside a unit that is not current, or null when it is.
 *
 * @param choices What the product offers.
 * @param unit The selected label, or null.
 * @returns A short note, or null when there is nothing to warn about.
 */
export function unitNote(
	choices: readonly UnitChoice[],
	unit: string | null
): string | null {
	if (!unit) return null;
	const choice = choices.find((c) => c.key === unit);
	if (!choice || choice.live) return null;
	return choice.since
		? `not published since ${choice.since}`
		: 'not published';
}

/**
 * The tooltip on one unit's button.
 *
 * @param choice The unit.
 * @returns Where its numbers come from, or why they are not current.
 */
export function unitTitle(choice: UnitChoice): string {
	const note = unitNote([choice], choice.key);
	if (note) return `${choice.key}: ${note}`;
	return choice.from
		? `${choice.key}: converted from the current ${choice.from} images`
		: `${choice.key}: published and current`;
}

/**
 * Whether a stored unit still applies to a product.
 *
 * A unit restored from prefs after the product changed would be sent to a
 * product that does not have it, and the backend answers 400.
 *
 * @param choices What the product offers.
 * @param unit The stored label, or null.
 * @returns The unit when it still applies, otherwise the default.
 */
export function resolveUnit(
	choices: readonly UnitChoice[],
	unit: string | null
): string | null {
	if (unit && choices.some((c) => c.key === unit)) return unit;
	return defaultUnit(choices);
}
