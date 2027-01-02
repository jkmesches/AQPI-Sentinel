/**
 * Fetching a gauge's flow, and filling in its popup.
 */
import type { GaugeFetch } from '../gaugeSeries';
import { gaugeFlowHtml, hasForecast, type GaugeProps } from './gaugePopup';

/** A model run holds the next 18 hours, so the run this old reaches the present. */
export const PREVIOUS_RUN_H = 18;
const HOUR_MS = 3_600_000;
const FETCH_TIMEOUT_MS = 30_000;

/** What the popup's flow is fetched with. */
export interface FlowSource {
	fetcher?: typeof fetch;
	/** The current time, in milliseconds since the epoch. */
	now?: number;
}

/**
 * Write an hour the way the backend takes it.
 *
 * @param t Milliseconds since the epoch.
 * @returns The UTC hour as YYYYMMDD_HH.
 */
export function utcHourString(t: number): string {
	return new Date(t).toISOString().slice(0, 13).replaceAll('-', '').replace('T', '_');
}

/**
 * Fetch one series.
 *
 * @returns The reply, or null when it couldn't be fetched, which the popup names.
 */
async function fetchSeries(
	gauge: GaugeProps, kind: 'forecast' | 'observed', at: number, fetcher: typeof fetch
): Promise<GaugeFetch | null> {
	const query = new URLSearchParams(
		{ comid: gauge.comid, site: gauge.siteNo ?? '', kind, ts: utcHourString(at) });
	try {
		const r = await fetcher(`/api/upstream/stream_data?${query}`,
			{ signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) });
		return r.ok ? (await r.json()) as GaugeFetch : null;
	} catch {
		return null;
	}
}

/**
 * Fetch the observed flow for the 25 hours ending now.
 *
 * The hour matters. `get_observed_stream_data` takes a bare date too, and
 * answers it with the day ending at that date's 00Z, which late in the UTC
 * day stops up to 24 hours short of the forecast and leaves a hole between
 * the two series. Given the hour it runs to that hour instead, so the two
 * overlap the way the upstream's own chart shows them.
 *
 * Falls back one hour when the current one is not published yet, which the
 * upstream reports as a `status: unavailable` body rather than an error.
 *
 * @returns The reply, or null when neither hour could be fetched.
 */
async function fetchObserved(
	gauge: GaugeProps, now: number, fetcher: typeof fetch
): Promise<GaugeFetch | null> {
	const first = await fetchSeries(gauge, 'observed', now, fetcher);
	if (first?.headers && first.headers.length > 1) return first;
	return fetchSeries(gauge, 'observed', now - HOUR_MS, fetcher);
}

/**
 * Fetch a gauge's flow, and draw it in the popup.
 *
 * The forecast of 18 hours ago is for comparison, so the chart is drawn without
 * it first and again when it arrives. Without that reply nothing changes.
 *
 * @param gauge The gauge.
 * @param observed Whether it has observations.
 * @param slotOf Finds the popup's chart slot, which is gone once the popup closes.
 * @param source The fetch and the time to use.
 */
export async function showGaugeFlow(
	gauge: GaugeProps,
	observed: boolean,
	slotOf: () => Element | null | undefined,
	{ fetcher = fetch, now = Date.now() }: FlowSource = {}
): Promise<void> {
	const forecast = hasForecast(gauge);
	const older = forecast && observed
		? fetchSeries(gauge, 'forecast', now - PREVIOUS_RUN_H * HOUR_MS, fetcher) : null;
	const [fcst, obs] = await Promise.all([
		forecast ? fetchSeries(gauge, 'forecast', now, fetcher) : undefined,
		observed ? fetchObserved(gauge, now, fetcher) : undefined
	]);
	const draw = (previous: GaugeFetch | null): void => {
		const slot = slotOf();
		if (!slot) return;
		const html = gaugeFlowHtml(fcst, obs, now, gauge.tidal === true, previous);
		slot.innerHTML = html; // NOLINT(TS008): gaugePopup.ts escapes the text
	};
	draw(null);
	const previous = await older;
	// The same run again would draw the forecast twice.
	if (previous?.headers?.[1] && previous.headers[1] !== fcst?.headers?.[1]) draw(previous);
}
