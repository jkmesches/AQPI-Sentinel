/**
 * The stream-gauge hydrograph, as an SVG string.
 *
 * Pure, so a runner can reach it. The chart is built as markup rather than
 * with a charting library because it lives inside a MapLibre popup, which
 * MapLibre owns and may tear down at any moment; a component mounted in
 * there would have to survive that.
 *
 * Geometry only. The colors are CSS in `app.css`, where both themes are
 * defined against their own surface, so this module never names one.
 */
import type { GaugeFetch, GaugePoint, PreviousForecast } from '$lib/gaugeSeries';

/** Fits a 320px popup with its padding, so one unit draws about one pixel. */
export const GC_W = 288;
export const GC_H = 96;
/** Room for a six-character y label ("1.2e-3") in 12 px mono at 7.2 px each. */
export const GC_PAD_L = 48;
export const GC_PAD_R = 4;
export const GC_PAD_T = 8;
/** Room for the x labels under the axis, at the 12 px `.gc-tick` size in app.css. */
export const GC_PAD_B = 18;
/** Cap height of the 12 px tick face, to set a label's baseline below its top. */
const TICK_CAP = 9;

/** Below this, the two series are treated as meeting. */
const GAP_HOURS = 1.5;
const HOUR_MS = 3_600_000;

/** Headroom above the tallest point, so the peak is not on the frame. */
const TOP_HEADROOM = 1.08;

/**
 * Escape text bound for an SVG attribute or text node.
 *
 * @param s Raw text.
 * @returns The text with the five markup characters replaced.
 */
export function svgEsc(s: string): string {
	return s.replace(/[&<>"]/g, (c) =>
		({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c] as string);
}

/**
 * Render a value with enough significant figures to be readable.
 *
 * Flow spans several orders of magnitude between a dry creek and a storm, so
 * a fixed precision either loses the small values or pads the large ones.
 *
 * @param v The value.
 * @returns A short decimal, or exponential below 0.01.
 */
export function gaugeNum(v: number): string {
	if (v === 0) return '0';
	const a = Math.abs(v);
	if (a >= 100) return v.toFixed(0);
	if (a >= 1) return v.toFixed(2);
	if (a >= 0.01) return v.toFixed(3);
	return v.toExponential(1);
}

/**
 * A UTC day-and-time label.
 *
 * The day of the month as well as the hour, since the window spans two to
 * three days and a bare hour would not say which one.
 *
 * @param t Milliseconds since the epoch.
 * @returns A label like "20 1430Z".
 */
export function hhmm(t: number): string {
	const d = new Date(t);
	return `${String(d.getUTCDate()).padStart(2, '0')} `
		+ `${String(d.getUTCHours()).padStart(2, '0')}`
		+ `${String(d.getUTCMinutes()).padStart(2, '0')}Z`;
}

/**
 * The upstream's own columns, as a compact key and value list.
 *
 * @param j One fetch result.
 * @returns Markup for the popup body, or a muted "no data".
 */
export function gaugeSummaryHtml(j: GaugeFetch | null): string {
	if (!j?.headers || j.headers.length <= 1) {
		return '<span class="gauge-muted">no data</span>';
	}
	// The first column echoes the COMID, so it is skipped. Numbers go to 2dp
	// for readability.
	const pairs: string[] = [];
	const hdrs = j.headers.slice(1);
	const vals = (j.values ?? []).slice(1);
	for (let i = 0; i < hdrs.length && i < vals.length; i++) {
		const v = vals[i];
		const rendered = typeof v === 'number' ? v.toFixed(2) : svgEsc(String(v));
		pairs.push(`<span class="gauge-muted">${svgEsc(hdrs[i])}:</span> ${rendered}`);
	}
	return pairs.join('  ·  ');
}

/**
 * Say how long the observed trace has been missing, when it has.
 *
 * The two series normally overlap by an hour or two, because observed runs
 * to the current hour and the forecast starts a little before it. A hole
 * therefore means the upstream is behind on observations for this site
 * rather than that the chart is drawn wrong, and a reader watching a rising
 * creek needs to be told which.
 *
 * @param obs Observed points, oldest first.
 * @param fcst Forecast points, oldest first.
 * @returns A muted note, or an empty string when the series meet.
 */
export function gapNote(obs: GaugePoint[], fcst: GaugePoint[]): string {
	if (obs.length === 0 || fcst.length === 0) return '';
	const gapH = (fcst[0].t - obs[obs.length - 1].t) / HOUR_MS;
	if (gapH < GAP_HOURS) return '';
	return '<div class="gauge-muted" style="margin-top:3px">'
		+ `no observations for ${Math.round(gapH)} h before the forecast`
		+ ' starts</div>';
}

/**
 * Label the top, zero, and a bottom below zero.
 *
 * Zero always has its label. An end that is too close to it goes without.
 *
 * @param top The value at the top.
 * @param bottom The value at the bottom, zero or less.
 * @param y Where a value sits.
 * @returns The labels as SVG text.
 */
function yTicks(top: number, bottom: number, y: (v: number) => number): string {
	const baseline = (v: number) => (v === top ? GC_PAD_T + TICK_CAP
		: v === bottom ? GC_H - GC_PAD_B : y(v) + TICK_CAP / 2);
	const apart = (v: number) => v === 0 || Math.abs(baseline(v) - baseline(0)) > TICK_CAP + 2;
	return [...new Set([top, 0, bottom])].filter(apart).map((v) =>
		`<text class="gc-tick" x="${GC_PAD_L - 4}" y="${baseline(v).toFixed(1)}"`
		+ ` text-anchor="end">${svgEsc(gaugeNum(v))}</text>`).join('');
}

/** One line of the chart. */
interface NamedSeries {
	name: string;
	points: GaugePoint[];
}

/**
 * Lay an invisible strip over each hour, whose tooltip gives all its values.
 *
 * The tooltips are native, so they need no script inside a popup that MapLibre
 * owns and may tear down at any moment.
 *
 * @param series The lines of the chart.
 * @param x Where an instant sits.
 * @returns The strips as SVG.
 */
function hitStrips(series: readonly NamedSeries[], x: (t: number) => number): string {
	const values = new Map<number, string[]>();
	for (const { name, points } of series) {
		for (const p of points) {
			values.set(p.t, [...(values.get(p.t) ?? []), `${name} ${gaugeNum(p.v)}`]);
		}
	}
	return [...values].map(([t, named]) =>
		`<rect class="gc-hit" x="${(x(t) - 4).toFixed(1)}" y="${GC_PAD_T}"`
		+ ` width="8" height="${GC_H - GC_PAD_T - GC_PAD_B}">`
		+ `<title>${svgEsc(hhmm(t))} ${svgEsc(named.join(', '))}</title></rect>`).join('');
}

/**
 * Draw observed and forecast flow as one hydrograph.
 *
 * One y axis, because both series are the same measure, and it includes zero
 * because flow has a true zero. It goes below zero only for a gauge where the
 * water runs upstream at times, as it does with the tide. Forecast is dashed as well as
 * differently colored, so the two are told apart without relying on hue. A
 * dotted rule marks now, which is the only thing separating the measured
 * part of the line from the predicted part. An older forecast runs under the
 * observed line in the text's color, and its distance from that line is how
 * far off it was.
 *
 * Both files hold cubic meters per second. The National Water Model states
 * its unit, and the observations equal USGS's cubic feet times 0.0283168
 * (checked 2027-01-01).
 *
 * @param obs Observed points, oldest first.
 * @param fcst Forecast points, oldest first.
 * @param now Milliseconds since the epoch, for the rule. Injectable.
 * @param previous An older forecast. Without an observed line in its hours there
 *     is nothing to hold it against, and it is left out.
 * @returns SVG markup, or an empty string when there is nothing to draw.
 */
export function gaugeChartSvg(
	obs: GaugePoint[],
	fcst: GaugePoint[],
	now: number = Date.now(),
	previous: PreviousForecast | null = null
): string {
	const measured = (p: GaugePoint) => p.t >= obs[0].t && p.t <= obs[obs.length - 1].t;
	const older = obs.length > 1 && previous?.points.some(measured) ? previous : null;
	const olderName = older ? `forecast ${older.ageH} h ago` : '';
	const all = [...obs, ...fcst, ...(older?.points ?? [])];
	if (all.length < 2) return '';
	const t0 = Math.min(...all.map((p) => p.t));
	const t1 = Math.max(...all.map((p) => p.t));
	const vmax = Math.max(...all.map((p) => p.v));
	const bottom = Math.min(0, ...all.map((p) => p.v)) * TOP_HEADROOM;
	if (!(t1 > t0)) return '';
	// A flat-zero series still deserves a readable axis rather than a
	// divide-by-zero, so give it a nominal top.
	const top = vmax > 0 ? vmax * TOP_HEADROOM : bottom < 0 ? 0 : 1;
	const x = (t: number) =>
		GC_PAD_L + ((t - t0) / (t1 - t0)) * (GC_W - GC_PAD_L - GC_PAD_R);
	const y = (v: number) =>
		GC_H - GC_PAD_B - ((v - bottom) / (top - bottom)) * (GC_H - GC_PAD_T - GC_PAD_B);
	const path = (pts: GaugePoint[]) =>
		pts.map((p, i) => `${i ? 'L' : 'M'}${x(p.t).toFixed(1)} ${y(p.v).toFixed(1)}`)
			.join(' ');

	const nowRule = now > t0 && now < t1
		? `<line class="gc-now" x1="${x(now).toFixed(1)}" y1="${GC_PAD_T}" `
			+ `x2="${x(now).toFixed(1)}" y2="${GC_H - GC_PAD_B}"></line>`
		: '';

	// Mark a hole between the two series rather than leaving blank plot
	// area, which reads as a broken chart. Normally they overlap and nothing
	// is drawn here. See gapNote.
	const gapStart = obs.length ? obs[obs.length - 1].t : 0;
	const gapEnd = fcst.length ? fcst[0].t : 0;
	const gapBand = gapStart && gapEnd && gapEnd - gapStart > GAP_HOURS * HOUR_MS
		? `<rect class="gc-gap" x="${x(gapStart).toFixed(1)}" y="${GC_PAD_T}"`
			+ ` width="${(x(gapEnd) - x(gapStart)).toFixed(1)}"`
			+ ` height="${GC_H - GC_PAD_T - GC_PAD_B}"></rect>`
			+ `<text class="gc-gaplabel" x="${((x(gapStart) + x(gapEnd)) / 2).toFixed(1)}"`
			+ ` y="${(GC_H - GC_PAD_B + GC_PAD_T + TICK_CAP) / 2}" text-anchor="middle">`
			+ 'no data</text>'
		: '';

	const series = [
		{ name: 'observed', points: obs }, { name: 'forecast', points: fcst },
		{ name: olderName, points: older?.points ?? [] }
	].filter((s) => s.points.length > 0);
	const hits = hitStrips(series, x);
	const names = new Intl.ListFormat('en').format(series.map((s) => s.name));
	return `
			<svg class="gauge-chart" viewBox="0 0 ${GC_W} ${GC_H}" role="img"
			     aria-label="${names} flow, ${svgEsc(hhmm(t0))} to ${svgEsc(hhmm(t1))}">
				<line class="gc-axis" x1="${GC_PAD_L}" y1="${y(0).toFixed(1)}"
				      x2="${GC_W - GC_PAD_R}" y2="${y(0).toFixed(1)}"></line>
				${yTicks(top, bottom, y)}
				<text class="gc-tick" x="${GC_PAD_L}" y="${GC_H - 3}">${svgEsc(hhmm(t0))}</text>
				<text class="gc-tick" x="${GC_W - GC_PAD_R}" y="${GC_H - 3}"
				      text-anchor="end">${svgEsc(hhmm(t1))}</text>
				${gapBand}
				${nowRule}
				${older ? `<path class="gc-prev" d="${path(older.points)}"></path>` : ''}
				${obs.length > 1 ? `<path class="gc-obs" d="${path(obs)}"></path>` : ''}
				${fcst.length > 1 ? `<path class="gc-fcst" d="${path(fcst)}"></path>` : ''}
				${hits}
			</svg>
			<div class="gauge-legend">
				${obs.length ? '<span><i class="gl-obs"></i>observed</span>' : ''}
				${fcst.length ? '<span><i class="gl-fcst"></i>forecast</span>' : ''}
				${older ? `<span><i class="gl-prev"></i>${olderName}</span>` : ''}
				<span class="gl-unit">m³/s</span>
			</div>
			${gapNote(obs, fcst)}`;
}
