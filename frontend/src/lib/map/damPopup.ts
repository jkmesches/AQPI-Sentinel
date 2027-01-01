/** A dam's popup, as an HTML string for a MapLibre popup. */
import { svgEsc } from './gaugeChart';

/**
 * One dam, as the marker's properties carry it.
 *
 * MapLibre drops a null on the way to the click event, so a value the
 * inventory doesn't have is either null or missing.
 */
export interface DamProps {
	name: string;
	/** Its other names. Most are the lake's, and some are the dam's. */
	also?: string;
	river?: string;
	storage_af?: number | null;
	height_ft?: number | null;
	year?: number | null;
	purpose?: string;
}

const MILLION_M3_PER_ACRE_FOOT = 0.00123348184;
const M_PER_FOOT = 0.3048;

const shown = (value: number, digits: number) =>
	value.toLocaleString('en-US', { maximumSignificantDigits: digits });

/**
 * Write a dam's storage in acre-feet and in cubic meters.
 *
 * @param acreFeet The storage.
 * @returns The text, or an empty string when it isn't known.
 */
export function storageText(acreFeet: number | null | undefined): string {
	if (acreFeet == null || !Number.isFinite(acreFeet)) return '';
	const millions = acreFeet * MILLION_M3_PER_ACRE_FOOT;
	const metric = millions >= 100 ? `${shown(millions / 1000, 3)} km³`
		: `${shown(millions, 2)} million m³`;
	return `${Math.round(acreFeet).toLocaleString('en-US')} acre-ft (${metric})`;
}

/**
 * Write a dam's height in feet and in meters.
 *
 * @param feet The height.
 * @returns The text, or an empty string when it isn't known.
 */
export function heightText(feet: number | null | undefined): string {
	if (feet == null || !Number.isFinite(feet)) return '';
	return `${Math.round(feet)} ft (${Math.round(feet * M_PER_FOOT)} m)`;
}

/**
 * Lay out a dam's popup.
 *
 * @param dam The dam.
 * @returns Markup, with a row for each value the inventory has.
 */
export function damPopupHtml(dam: DamProps): string {
	const rows = [
		['also', dam.also ?? ''],
		['river', dam.river ?? ''],
		['storage', storageText(dam.storage_af)],
		['height', heightText(dam.height_ft)],
		['purpose', String(dam.purpose ?? '').toLowerCase()],
		['built', dam.year ? String(dam.year) : '']
	].filter(([, value]) => value).map(([label, value]) =>
		`<span class="gauge-muted">${label}</span><span>${svgEsc(String(value))}</span>`).join('');
	return `<div class="gauge-popup"><div class="gauge-title">${svgEsc(String(dam.name))}</div>`
		+ `<div class="dam-rows">${rows}</div></div>`;
}
