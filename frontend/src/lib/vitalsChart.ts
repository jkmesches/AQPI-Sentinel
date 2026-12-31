/** The geometry of a vitals chart: scales, ticks, and paths. No DOM, so it can be tested alone. */

export interface Box {
	readonly left: number;
	readonly top: number;
	readonly width: number;
	readonly height: number;
}

export interface Tick {
	readonly at: number;
	readonly label: string;
}

type Values = readonly (number | null)[];

/**
 * A round top for an axis that starts at zero.
 *
 * @param highest The largest value to show. Zero or less gives 1, so an idle reading draws on
 *   the baseline.
 */
export function niceTop(highest: number): number {
	if (!Number.isFinite(highest) || highest <= 0) return 1;
	const power = 10 ** Math.floor(Math.log10(highest));
	const step = [1, 2, 2.5, 5, 10].find((s) => s * power >= highest) ?? 10;
	return step * power;
}

/** The largest value in some lines, or 0 when there is none. */
export function highestOf(lines: readonly Values[]): number {
	let highest = 0;
	for (const line of lines) for (const v of line) if (v !== null && v > highest) highest = v;
	return highest;
}

/** The last value among a line's final `within` points, or null when they are all missing. */
export function lastValue(values: Values, within: number): number | null {
	const recent = values.slice(-Math.max(1, within));
	return recent.findLast((v) => v !== null) ?? null;
}

/**
 * The point a key moves to, or undefined for a key that doesn't move it.
 *
 * @param key The key's name, as in `KeyboardEvent.key`.
 * @param index The point now, or null when none is chosen, which counts as the last one.
 * @param count The number of points, at least 1.
 */
export function indexAfterKey(
	key: string,
	index: number | null,
	count: number
): number | undefined {
	const last = count - 1;
	const now = index ?? last;
	const page = Math.max(1, Math.round(count / 10));
	const to: Readonly<Record<string, number>> = {
		ArrowLeft: now - 1,
		ArrowDown: now - 1,
		ArrowRight: now + 1,
		ArrowUp: now + 1,
		PageDown: now - page,
		PageUp: now + page,
		Home: 0,
		End: last
	};
	const next = to[key];
	return next === undefined ? undefined : Math.min(last, Math.max(0, next));
}

/** The horizontal place of a point's middle. */
export function xOf(index: number, count: number, box: Box): number {
	return box.left + ((index + 0.5) / Math.max(1, count)) * box.width;
}

/** The vertical place of a value on an axis from 0 to `top`, kept inside the box. */
export function yOf(value: number, top: number, box: Box): number {
	const share = Math.min(1, Math.max(0, value / top));
	return box.top + (1 - share) * box.height;
}

/** The point under a horizontal place, or null outside the box. */
export function indexAt(x: number, count: number, box: Box): number | null {
	if (count < 1 || x < box.left || x > box.left + box.width) return null;
	return Math.min(count - 1, Math.floor(((x - box.left) / box.width) * count));
}

/**
 * An SVG path through a line's values.
 *
 * A missing value breaks the line, so time without readings never looks like a steady reading. A
 * value with none on either side is drawn as a short dash, which a zero-length path would hide.
 */
export function linePath(values: Values, top: number, box: Box): string {
	const parts: string[] = [];
	const half = Math.min(1.5, box.width / Math.max(1, values.length) / 2);
	values.forEach((v, i) => {
		if (v === null) return;
		const x = xOf(i, values.length, box);
		const y = yOf(v, top, box).toFixed(1);
		const starts = i === 0 || values[i - 1] === null;
		const ends = i === values.length - 1 || values[i + 1] === null;
		if (starts && ends) parts.push(`M${(x - half).toFixed(1)} ${y}h${(2 * half).toFixed(1)}`);
		else parts.push(`${starts ? 'M' : 'L'}${x.toFixed(1)} ${y}`);
	});
	return parts.join('');
}

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const TICK_STEPS = [
	10 * MINUTE, 15 * MINUTE, 30 * MINUTE, HOUR, 2 * HOUR, 3 * HOUR, 6 * HOUR, 12 * HOUR,
	DAY, 2 * DAY, 7 * DAY, 14 * DAY, 30 * DAY
];

/**
 * Round UTC times along the axis, with labels.
 *
 * @param start The first time, ms since 1970.
 * @param end The last time, ms since 1970.
 * @param most The most ticks that fit.
 */
export function timeTicks(start: number, end: number, most: number): Tick[] {
	const span = end - start;
	if (!(span > 0) || most < 1) return [];
	// A period is a point or two longer than its name, which must not cost it half its labels.
	const step = TICK_STEPS.find((s) => span / s <= most + 0.5) ?? span;
	const ticks: Tick[] = [];
	for (let t = Math.ceil(start / step) * step; t <= end; t += step) {
		const iso = new Date(t).toISOString();
		ticks.push({ at: t, label: step >= DAY || t % DAY === 0 ? iso.slice(5, 10) : iso.slice(11, 16) });
	}
	return ticks;
}
