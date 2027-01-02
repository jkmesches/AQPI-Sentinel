/**
 * How much water a stream gauge measures, against the same day in other years.
 *
 * The backend ranks the gauges, and backend/flow_percentiles.py has the rules.
 * This module gives the classes their colors, their dots, and their words, for
 * the map, its key, and the popup.
 */
import { PALETTE, type PaletteTheme } from '../palette';

/** How old the gauge list may get before its classes say nothing about now. */
export const RANK_MAX_AGE_MS = 60 * 60_000;

/**
 * Tell whether the classes of a gauge list still hold.
 *
 * @param seenAt When the list was fetched, in milliseconds since the epoch.
 * @param now The current time. A clock that was set back by over an hour counts
 *     as an old list, since its age can't be known.
 * @returns True within an hour.
 */
export function isCurrent(seenAt: number, now: number): boolean {
	return Math.abs(now - seenAt) <= RANK_MAX_AGE_MS;
}

/** USGS's classes, as the backend names them. */
export type FlowClass = 'much_below' | 'below' | 'normal' | 'above' | 'much_above';

/** One class as it is drawn and named. */
export interface FlowClassStyle {
	id: FlowClass;
	name: string;
	color: string;
	/** In pixels, before the "Element size" setting. */
	radius: number;
	/** Whether the dot has a heavy ring, so the outer classes don't rely on color. */
	ring: boolean;
}

/**
 * The classes, from the least water to the most.
 *
 * Brown to blue, which stays apart for the common kinds of color blindness: two
 * neighbors are at least 17 apart as OKLab distance x100, with normal vision and
 * simulated protanopia, deuteranopia, and tritanopia. Both themes share the
 * colors. They are duller than the radar's oranges and blues, and the outline
 * sets them off from an echo and from the light map.
 */
export const FLOW_CLASSES: readonly FlowClassStyle[] = [
	{ id: 'much_below', name: 'much below normal', color: '#b5560f', radius: 5, ring: true },
	{ id: 'below', name: 'below normal', color: '#e2a673', radius: 5, ring: false },
	{ id: 'normal', name: 'normal', color: '#f1f1ea', radius: 5, ring: false },
	{ id: 'above', name: 'above normal', color: '#8cb9ee', radius: 5.5, ring: false },
	{ id: 'much_above', name: 'much above normal', color: '#3a6fe0', radius: 7, ring: true }
];

/** The line around a dot. */
export interface DotEdge {
	color: string;
	width: number;
}

/**
 * Give the line around a ranked gauge's dot.
 *
 * @param style The gauge's class.
 * @param theme The theme in use.
 * @returns A heavy ring in the text's color for an outer class, or a thin dark outline.
 */
export function dotEdge(style: FlowClassStyle, theme: PaletteTheme): DotEdge {
	const { canvas, default: text } = PALETTE[theme];
	if (style.ring) return { color: text, width: 2 };
	return { color: theme === 'light' ? text : canvas, width: 1 };
}

/** What the gauge list says of a gauge that could be ranked. */
export interface FlowRank {
	flow_class?: string;
	percentile?: number;
	/** `below` or `above` for a flow outside the published percentiles, else empty. */
	percentile_bound?: string;
	/** The calendar day it was compared with, as MM-DD. */
	flow_day?: string;
	/** The mean flow of the last 24 hours, where that was ranked instead of the newest reading. */
	flow_mean_m3s?: number;
}

/**
 * Find a class by the backend's name for it.
 *
 * @param id The name, if the gauge has a class.
 * @returns The class, or undefined for no name or an unknown one.
 */
export function flowClassOf(id: string | undefined): FlowClassStyle | undefined {
	return FLOW_CLASSES.find((c) => c.id === id);
}

/**
 * Write a whole number as an ordinal.
 *
 * @param n The number, zero or more.
 * @returns For example "1st", "12th", or "92nd".
 */
export function ordinal(n: number): string {
	const teens = n % 100 >= 11 && n % 100 <= 13;
	return `${n}${teens ? 'th' : ['th', 'st', 'nd', 'rd'][n % 10] ?? 'th'}`;
}

const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
	'September', 'October', 'November', 'December'];

/** Write a day such as "01-01" as "January 1", or nothing for anything else. */
function dayName(day: string | undefined): string {
	const [, month, date] = (/^(\d\d)-(\d\d)$/.exec(day ?? '') ?? []).map(Number);
	// A leap year, so February has all its days. February 30 comes back as March 1.
	const real = new Date(Date.UTC(2028, month - 1, date));
	return real.getUTCMonth() === month - 1 && date > 0 ? `${MONTHS[month - 1]} ${date}` : '';
}

/**
 * Say where a gauge's flow stands among those of its day.
 *
 * @param rank What the list says of the gauge.
 * @returns For example "92nd percentile for January 1" or "above the 95th
 *     percentile for January 1", or an empty string for a gauge without a rank.
 *     A tidal gauge's text ends in "(24-hour mean)".
 */
export function rankText(rank: FlowRank): string {
	const { percentile, percentile_bound: side } = rank;
	const day = dayName(rank.flow_day);
	if (!day || percentile === undefined || !Number.isInteger(percentile)) return '';
	if (percentile < 0 || percentile > 100) return '';
	const outside = side === 'above' || side === 'below' ? `${side} the ` : '';
	const basis = rank.flow_mean_m3s === undefined ? '' : ' (24-hour mean)';
	return `${outside}${ordinal(percentile)} percentile for ${day}${basis}`;
}
