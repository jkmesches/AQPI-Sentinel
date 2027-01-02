/**
 * The stream gauge popup's text, as HTML strings for a MapLibre popup.
 *
 * Most of the map's gauges have a forecast and no observations. The forecast
 * is for a river reach, so a gauge on a canal beside the river, or one that
 * measures a part of its flow, doesn't show it.
 */
import { gaugeSeries, previousForecast, type GaugeFetch } from '../gaugeSeries';
import { gaugeChartSvg, gaugeSummaryHtml, svgEsc } from './gaugeChart';
import { flowClassOf, isCurrent } from './flowClass';

/** One gauge, as the marker's properties carry it. */
export interface GaugeProps {
	comid: string;
	name?: string;
	siteNo?: string;
	kind?: string;
	tidal?: boolean;
	/** The class of its flow, as flowClass.ts names them. Empty for a gauge without one. */
	flowClass?: string;
	/** Where its flow stands among those of its day, in words. */
	rank?: string;
	/** When the gauge list was fetched, in milliseconds since the epoch. */
	seenAt?: number;
}

/** What a gauge measures, where that isn't a river's whole flow. */
const OTHER_KINDS: Record<string, string> = {
	canal: 'a canal or pipe',
	reservoir: 'a reservoir',
	release: 'a part of the river\'s flow'
};

/**
 * Tell whether the river's forecast applies to a gauge.
 *
 * @param gauge The gauge.
 * @returns True for a river gauge, and for one whose kind isn't known.
 */
export function hasForecast(gauge: GaugeProps): boolean {
	return !Object.hasOwn(OTHER_KINDS, gauge.kind ?? '');
}

/**
 * Name the gauge by its location, with the COMID and the USGS number below.
 *
 * @param gauge The gauge.
 * @returns Markup for the popup's head. Without a name, the COMID is the title.
 */
export function gaugeTitleHtml(gauge: GaugeProps): string {
	const comid = `COMID ${svgEsc(gauge.comid)}`;
	if (!gauge.name) return `<div class="gauge-title">${comid}</div>`;
	const site = gauge.siteNo ? ` · USGS ${svgEsc(gauge.siteNo)}` : '';
	return `<div class="gauge-title">${svgEsc(gauge.name)}</div>`
		+ `<div class="gauge-muted">${comid}${site}</div>`;
}

/**
 * Lay out the popup as it opens, before the flow has arrived.
 *
 * @param gauge The gauge.
 * @param observed Whether this gauge's observations are fetched.
 * @param now Milliseconds since the epoch. Injectable. The search box can hold
 *     a list for hours, and how full a river was then is left out.
 * @returns Markup, with a `[data-slot="chart"]` element if there is flow to show.
 */
export function gaugePopupHtml(
	gauge: GaugeProps, observed: boolean, now: number = Date.now()
): string {
	const flowClass = isCurrent(gauge.seenAt ?? 0, now) ? flowClassOf(gauge.flowClass) : undefined;
	const condition = flowClass
		? `<div>${flowClass.name}</div><div class="gauge-muted">${svgEsc(gauge.rank ?? '')}</div>`
		: '';
	const other = hasForecast(gauge) ? '' : OTHER_KINDS[gauge.kind ?? ''];
	const notes = [
		other && `measures ${other}, so the river's forecast isn't shown`,
		!other && gauge.tidal && 'tidal, and the forecast leaves out the tide',
		!observed && (other ? 'no recent observations' : 'forecast only, no recent observations')
	].filter(Boolean).map((note) => `<div class="gauge-muted">${note}</div>`).join('');
	const slot = observed || !other
		? '<div class="gauge-rows"><div data-slot="chart">'
			+ '<span class="gauge-muted">loading flow…</span></div></div>'
		: '';
	return `<div class="gauge-popup">${gaugeTitleHtml(gauge)}${condition}${notes}${slot}</div>`;
}

/**
 * Name a series the chart should have and doesn't.
 *
 * A gauge that sent nothing and a file that couldn't be read look the same on
 * the chart, and only the first says something about the gauge.
 *
 * @param fcst The forecast reply, as `gaugeFlowHtml` takes it.
 * @param obs The observations reply, as `gaugeFlowHtml` takes it.
 * @returns Markup, empty when nothing is missing.
 */
function missingHtml(
	fcst: GaugeFetch | null | undefined,
	obs: GaugeFetch | null | undefined
): string {
	const notes: string[] = [];
	if (obs !== undefined && gaugeSeries(obs).length === 0) {
		const silent = obs?.status === 'ok' || obs?.status === 'no_observations';
		notes.push(silent ? 'no observations in the last 24 h' : 'observations unavailable');
	}
	if (fcst !== undefined && gaugeSeries(fcst).length === 0) notes.push('forecast unavailable');
	return notes.map((note) => `<div class="gauge-muted">${note}</div>`).join('');
}

/**
 * Draw the flow, or list its figures when there are too few points for a line.
 *
 * @param fcst The forecast reply, null when it couldn't be fetched, or
 *     undefined for a gauge it doesn't apply to.
 * @param obs The observations reply, null when it couldn't be fetched, or
 *     undefined for a gauge without them.
 * @param now Milliseconds since the epoch. Injectable.
 * @param tidal Whether the tide reaches the gauge.
 * @param older The reply with the forecast of some hours ago, if there is one.
 * @returns Markup for the popup's chart slot.
 */
export function gaugeFlowHtml(
	fcst: GaugeFetch | null | undefined,
	obs: GaugeFetch | null | undefined,
	now: number = Date.now(),
	tidal = false,
	older: GaugeFetch | null = null
): string {
	const readings = gaugeSeries(obs ?? null);
	const chart = gaugeChartSvg(
		readings, gaugeSeries(fcst ?? null), now, previousForecast(older, now));
	// A canal at rest can read a hair below zero, which isn't a flow upstream.
	const upstream = tidal && readings.some((p) => p.v < 0)
		? '<div class="gauge-muted">below 0, the flow runs upstream</div>' : '';
	if (chart) return chart + upstream + missingHtml(fcst, obs);
	const line = (label: string, reply: GaugeFetch | null) =>
		`<div><span class="gauge-muted">${label}:</span> ${gaugeSummaryHtml(reply)}</div>`;
	return (fcst === undefined ? '' : line('forecast', fcst))
		+ (obs === undefined ? '' : line('observed', obs));
}
