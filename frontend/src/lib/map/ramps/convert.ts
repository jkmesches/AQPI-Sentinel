/**
 * Reading a product's images in a unit they weren't painted in.
 *
 * The colors stay put and the numbers beside them are multiplied, so the
 * legend and the readout both follow from one converted table and can't
 * disagree with each other.
 */

import type { Ramp } from './invert';

/** Millimeters in one inch, by definition. */
export const MM_PER_INCH = 25.4;

/** The conversions on offer, as "from>to", with the factor for each. */
const FACTORS: ReadonlyMap<string, number> = new Map([
	['in>mm', MM_PER_INCH],
	['in/h>mm/h', MM_PER_INCH]
]);

/**
 * Each converted table, by its source and then its unit.
 *
 * `invert` caches its tolerances per ramp object, and a new object per
 * mouse move would rebuild them for all 256 stops.
 */
const CONVERTED = new WeakMap<Ramp, Map<string, Ramp>>();

/**
 * One ramp with its values in another unit.
 *
 * @param ramp The table the images were painted from.
 * @param unit The unit to show.
 * @returns The ramp itself when it is already in that unit, a converted
 *     copy, or null when no factor between the two units is known. The
 *     caller then draws no legend and reads no value.
 */
export function rampInUnit(ramp: Ramp, unit: string): Ramp | null {
	if (ramp.unit === unit) return ramp;
	const factor = FACTORS.get(`${ramp.unit}>${unit}`);
	if (factor === undefined) return null;
	let byUnit = CONVERTED.get(ramp);
	if (!byUnit) {
		byUnit = new Map();
		CONVERTED.set(ramp, byUnit);
	}
	let out = byUnit.get(unit);
	if (!out) {
		out = scaleRamp(ramp, unit, factor);
		byUnit.set(unit, out);
	}
	return out;
}

/**
 * Multiply every value a ramp carries.
 *
 * @param ramp The table.
 * @param unit The label of the new unit.
 * @param factor New units per old unit.
 * @returns A new ramp with the same colors in the same places.
 */
function scaleRamp(ramp: Ramp, unit: string, factor: number): Ramp {
	const out: Ramp = {
		...ramp,
		unit,
		label: ramp.label.replace(`[${ramp.unit}]`, `[${unit}]`),
		min: ramp.min * factor,
		max: ramp.max * factor,
		stops: ramp.stops.map((s) => ({
			...s, value: s.value * factor, lo: s.lo * factor, hi: s.hi * factor
		}))
	};
	if (ramp.ticks) {
		out.ticks = ramp.ticks.map((t) => ({ ...t, value: t.value * factor }));
	}
	if (ramp.built_from) {
		out.built_from = {
			...ramp.built_from,
			vmin: ramp.built_from.vmin * factor,
			vmax: ramp.built_from.vmax * factor
		};
	}
	return out;
}
