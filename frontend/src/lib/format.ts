// Common formatters. Tabular figures throughout.

export function fmtAge(seconds: number, opts: { signed?: boolean } = {}): string {
	const total = Math.floor(Math.abs(seconds));
	const sign = opts.signed ? (seconds < 0 ? '-' : '+') : '';
	if (total < 60) return `${sign}${total}s`;
	if (total < 3600) {
		const m = Math.floor(total / 60);
		const s = total % 60;
		return `${sign}${m}m${s ? s + 's' : ''}`;
	}
	// >= 1h: compound (e.g. "6d12h37m")
	const d = Math.floor(total / 86400);
	const h = Math.floor((total % 86400) / 3600);
	const m = Math.floor((total % 3600) / 60);
	let out = '';
	if (d) out += `${d}d`;
	if (h || d) out += `${h}h`;
	out += `${m}m`;
	return `${sign}${out}`;
}

export function fmtBytes(b: number): string {
	if (b < 1024) return `${b} B`;
	if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
	return `${(b / 1024 / 1024).toFixed(1)} MB`;
}

export function fmtUtcClock(iso: string): string {
	const d = new Date(iso);
	return d.toISOString().slice(11, 19) + 'Z';
}

export function statusColor(s: string): string {
	return (
		{
			pass: 'text-[var(--color-ok)]',
			warn: 'text-[var(--color-warn)]',
			fail: 'text-[var(--color-fail)]',
			error: 'text-[var(--color-error)]',
			skip: 'text-[var(--color-muted)]'
		}[s] ?? 'text-[var(--color-muted)]'
	);
}

export function statusDotBg(s: string): string {
	return (
		{
			pass: 'bg-[var(--color-ok)]',
			warn: 'bg-[var(--color-warn)]',
			fail: 'bg-[var(--color-fail)]',
			error: 'bg-[var(--color-error)]',
			skip: 'bg-[var(--color-muted)]',
			critical: 'bg-[var(--color-critical)]',
			info: 'bg-[var(--color-info)]'
		}[s] ?? 'bg-[var(--color-muted)]'
	);
}

export function statusBorder(s: string): string {
	return (
		{
			pass: 'border-[var(--color-ok)]/40',
			warn: 'border-[var(--color-warn)]/40',
			fail: 'border-[var(--color-fail)]/45',
			error: 'border-[var(--color-error)]/45',
			skip: 'border-[var(--color-faint)]'
		}[s] ?? 'border-[var(--color-faint)]'
	);
}

export function statusText(s: string): string {
	return (
		{
			pass: 'text-[var(--color-ok)]',
			warn: 'text-[var(--color-warn)]',
			fail: 'text-[var(--color-fail)]',
			error: 'text-[var(--color-error)]',
			skip: 'text-[var(--color-muted)]',
			critical: 'text-[var(--color-critical)]',
			info: 'text-[var(--color-info)]'
		}[s] ?? 'text-[var(--color-muted)]'
	);
}

// === Stage vocabulary ===
//
// Internal stage IDs (L0…L4-T1T2) stay in the data layer for filtering and
// grouping. Anything rendered to a user goes through stageLabel().
// stageTechCode() returns the short technical tag (L0…L4) for tooltips
// and email footers so the mapping is still discoverable.
//
// Names approved 2026-05-18.
// The canonical stage list. EVERY enumeration of stages must derive from this —
// filters, pickers, timeline ordering, rollup groupings. v0.5.0 added LB1/LB2 and
// updated only the label lookups below, which left eight separate hard-coded copies
// of ['L0','L1','L2','L3','L4-T1T2'] silently dropping the new stages from the
// timeline, history, silence picker, report export and mobile views.
//
// Backend stages sit immediately after the radarca stage they correspond to, so the
// two views of the same thing are adjacent wherever stages are listed in order.
export const ALL_STAGES = [
	'L0', 'L1', 'LB1', 'L2', 'LB2', 'LB3', 'L3', 'L4-T1T2', 'SRV'
] as const;
export type Stage = (typeof ALL_STAGES)[number];

/** Dropdown/filter options. `hint` carries the short technical code where the UI shows it. */
export function stageOptions(withHint = false): { value: string; label: string; hint?: string }[] {
	return ALL_STAGES.map((s) =>
		withHint
			? { value: s, label: stageLabel(s), hint: stageTechCode(s) }
			: { value: s, label: stageLabel(s) }
	);
}

/**
 * Which metric a check's sparkline plots, or null for checks that have none.
 *
 * One place, because the previous arrangement had the answer in three: the
 * store enumerated stages L1 and L2 to decide what to FETCH, and each rail
 * hard-coded a metric name to decide what to DRAW. The backend checks were
 * missing from the store's enumeration — doubly, since the L1 loop also
 * guarded on `layer1.product.` — so LB1 and LB2 rows asked for no series and
 * rendered an empty cell, while the data sat in metric_samples.
 *
 * That was the ninth hand-rolled stage enumeration. v0.5.1 found eight and
 * routed them through ALL_STAGES, but all eight were in .svelte pages and
 * this one is in a store, so the sweep missed it.
 *
 * All four families plot `headroom` — the fraction of the check's freshness
 * budget still unspent, 0..1, computed by backend.checks.helpers.headroom
 * against the very threshold the verdict uses. They deliberately plot the SAME
 * metric now. The radarca and backend radar checks even divide by the same
 * per-radar `silent_fail_s`, so when one trace diverges from the other that is
 * the two sources genuinely disagreeing rather than two scales disagreeing.
 *
 * What this replaced: radarca radars plotted `images_Reflectivity` and the
 * other three plotted `age_s`. Two shapes in one rail meant a reader had to
 * know which family a row belonged to before the trace meant anything, and
 * `age_s` is not comparable across rows anyway — the radar limits alone span
 * 300 s to 1080 s. The image count survives as the sparkline's trailing count
 * label; it is no longer the trace.
 */
/**
 * Which stage is the backend-read view of which radarca-derived stage.
 *
 * `LB1` reads the same products off the filesystem that `L1` scrapes from
 * radarca, and `LB2` does the same for the radars `L2` watches. They are two
 * observations of one thing, which is why the home rails pair them on a row
 * and the timeline puts them adjacent.
 *
 * One map rather than a check scattered across the surfaces that need it —
 * this codebase has been bitten repeatedly by stage knowledge living in
 * whichever file happened to need it first.
 */
export const BACKEND_STAGE_OF: Record<string, string> = { L1: 'LB1', L2: 'LB2' };

/** The backend counterpart of a stage, or null if it has none. */
export function backendStageOf(stage: string): string | null {
	return BACKEND_STAGE_OF[stage] ?? null;
}

/** True for a stage that is itself a backend view (so it is never a block of its own). */
export function isBackendStage(stage: string): boolean {
	return Object.values(BACKEND_STAGE_OF).includes(stage);
}

/**
 * The X-band fleet correlation check, which is not a radar.
 *
 * It shares stage L2 with the six radars and used to render as a seventh row
 * in the Radars rail — with a UP/DOWN word, an empty sparkline (it measures a
 * count, not freshness, so it records no `headroom`), no image-QC dot, and a
 * target of `xband-fleet` that truncated to `xband-…`. It also made the rail
 * read "5/7" when there are six radars.
 *
 * It is a verdict ABOUT the rail, so it renders above it as a banner and only
 * when it has something to say. See backend/checks/layer2_radar.py.
 */
export const FLEET_CHECK_ID = 'layer2.xband.fleet';

/**
 * The backend-side fleet correlation, added 2026-10-05.
 *
 * Same shape and same reason as the L2 one — a verdict ABOUT the rail rather
 * than a row in it — but it reads the filesystem, so it can say something the
 * radarca-derived check cannot: CBAND arrives on a separate mount, so a
 * passing CBAND localises the fault to the X-band path. See
 * backend/checks/layer2_backend_radar.Layer2BackendFleetCheck.
 */
export const BACKEND_FLEET_CHECK_ID = 'layer2.backend.fleet';

/**
 * Two or more radars that stopped showing echo together, in stage LB3 with
 * the radars' own echo checks. See backend/checks/layer3_echo.py.
 */
export const ECHO_FLEET_CHECK_ID = 'layer3.echo.fleet';

/**
 * True for a correlation verdict that must NOT be rendered as a radar row.
 *
 * Both ids, because both share a stage with the radars they describe. Missing
 * the second would put `radar-fleet` in the rail as a seventh radar with an
 * empty sparkline — exactly the bug the L2 one was pulled out to fix, and the
 * rail's "5/7" count would come back with it.
 */
export function isFleetCheck(checkId: string): boolean {
	return checkId === FLEET_CHECK_ID || checkId === BACKEND_FLEET_CHECK_ID
		|| checkId === ECHO_FLEET_CHECK_ID;
}

export function sparklineMetric(checkId: string): string | null {
	if (checkId.startsWith('layer2.radar.'))   return 'headroom';
	if (checkId.startsWith('layer2.backend.')) return 'headroom';
	if (checkId.startsWith('layer1.product.')) return 'headroom';
	if (checkId.startsWith('layer1.backend.')) return 'headroom';
	if (checkId.startsWith('layer1.flow.'))    return 'headroom';
	// LB3. Participation plots headroom against its own contribution-age band
	// so it shares the fixed 0..1 axis with everything else; the DROPS producer
	// does too, against its informational limit.
	if (checkId.startsWith('layer3.composite.')) return 'headroom';
	if (checkId.startsWith('layer3.input.'))     return 'headroom';
	if (checkId === 'layer3.backend.drops')      return 'headroom';
	// L4 has no budget to normalize against, so it plots the measurement
	// itself. Coverage is the one that moves for a reason an operator can act
	// on: it rises and falls with the weather, and a frame that stops moving
	// while the others do is the frozen case the check exists to catch.
	if (checkId.startsWith('layer4.'))           return 'coverage_pct';
	return null;
}

/**
 * Which of a target's several checks owns the row's ARRIVAL trace.
 *
 * A radar now reports through up to three checks and they do not all measure
 * arrival: LB2 reads the raw volumes landing on disk, LB3 reads a composite
 * receipt written two steps later, and L2 reads what radarca says about it.
 * Only the first is data arrival. The collapsed row plots that one, so the
 * trace means the same thing on every row and is never quietly a measure of
 * the composite driver's health instead.
 *
 * Falls back to whatever the target does have — on a profile with no backend
 * mount there is no LB2 reading, and a row with no trace at all is worse than
 * one whose trace is the only reading available.
 */
export const ARRIVAL_STAGE_PRIORITY = ['LB2', 'L2', 'LB3'] as const;

export function arrivalRowOf<T extends { stage: string }>(rows: readonly T[]): T | null {
	for (const stage of ARRIVAL_STAGE_PRIORITY) {
		const hit = rows.find((r) => r.stage === stage);
		if (hit) return hit;
	}
	return rows[0] ?? null;
}

/**
 * Where a radar's row sits in the pipeline, for ordering its expander.
 *
 * The group reads top to bottom as the data moves: it ARRIVES on disk (LB2),
 * is STAGED where the composite will look (layer3.input), the composite USES
 * it (layer3.composite), and radarca reports on it last (L2). Sorting by stage
 * alone leaves the two LB3 families in whatever order the API returned them,
 * which is alphabetical — putting "composite" above "staged" and reversing the
 * only two rows whose order carries meaning, because the second is downstream
 * of the first and a reader diagnosing a gap works down the chain.
 *
 * Returns a rank; unknown stages sort last rather than first, so a stage added
 * without being placed here is visible at the bottom instead of silently
 * displacing the arrival row at the top.
 */
const RADAR_STAGE_ORDER = ['LB2', 'LB3', 'L2'];
// The echo check judges the pictures the radar has just sent, before staging.
const LB3_FAMILY_ORDER = ['layer3.echo.', 'layer3.input.', 'layer3.composite.'];

export function radarRowRank(row: { stage: string; check_id: string }): number {
	const stage = RADAR_STAGE_ORDER.indexOf(row.stage);
	const base = (stage < 0 ? RADAR_STAGE_ORDER.length : stage) * 10;
	const fam = LB3_FAMILY_ORDER.findIndex((p) => row.check_id.startsWith(p));
	return base + (fam < 0 ? LB3_FAMILY_ORDER.length : fam);
}

/**
 * A second series a rail shows as a NUMBER rather than as a trace, or null.
 *
 * The products rail prints each row's newest age next to it. That used to come
 * along for free because the sparkline itself plotted `age_s`; once the trace
 * became `headroom` nothing fetched `age_s` any more and the readout sat at
 * "—" permanently. It is a separate concern from what gets drawn, so it is a
 * separate question — and the store fetches the union of the two.
 */
export function readoutMetric(checkId: string): string | null {
	if (checkId.startsWith('layer1.product.')) return 'age_s';
	if (checkId.startsWith('layer1.backend.')) return 'age_s';
	if (checkId.startsWith('layer1.flow.'))    return 'age_s';
	if (checkId.startsWith('layer1.model.'))   return 'manifest_age_s';
	// The radar rows carried a sparkline and no value, so a row said that
	// something moved without saying what it is. The two stages spell the age
	// differently: L2 reads radarca's newest scan time as `primary_age_s`,
	// LB2 reads the newest volume on disk as `age_s`.
	if (checkId.startsWith('layer2.radar.'))   return 'primary_age_s';
	if (checkId.startsWith('layer2.backend.')) return 'age_s';
	// Paired with the coverage trace above, so a quality row carries the
	// image's self-similarity as its number and its echo coverage as its
	// shape. Both are fetched because the store asks for each check's
	// sparkline metric AND its readout metric.
	if (checkId.startsWith('layer4.'))         return 'autocorr';
	return null;
}

/**
 * How often a check is sampled, in the shortest form that stays exact.
 *
 * A row showing an age cannot be read without this. 55 minutes old is a fault
 * on a 2-minute radar and perfectly normal on a 30-minute forecast, and the
 * rail had no way to tell the two apart.
 *
 * @param seconds The check's cadence.
 * @returns A token like "30s", "2m" or "1h", or an empty string when the
 *     cadence is missing or not a positive number.
 */
export function fmtCadence(seconds: number | null | undefined): string {
	if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return '';
	if (seconds < 60) return `${Math.round(seconds)}s`;
	if (seconds % 3600 === 0) return `${seconds / 3600}h`;
	if (seconds < 3600) return `${Math.round(seconds / 60)}m`;
	return `${(seconds / 3600).toFixed(1)}h`;
}

/**
 * Seconds until a check is next sampled, from when it last finished.
 *
 * Negative when the run is overdue, which is itself worth seeing: a check past
 * its cadence is either slow or stuck, and both read as a stale row otherwise.
 *
 * @param finishedAt The last run's finish time, as the rollup publishes it.
 * @param cadenceS The check's cadence in seconds.
 * @param now The clock, for testing.
 * @returns Seconds remaining, or null when either input is unusable.
 */
export function secondsToNextRun(
	finishedAt: string | null | undefined,
	cadenceS: number | null | undefined,
	now: Date = new Date()
): number | null {
	if (!finishedAt) return null;
	if (typeof cadenceS !== 'number' || !Number.isFinite(cadenceS) || cadenceS <= 0) return null;
	const last = Date.parse(finishedAt);
	if (!Number.isFinite(last)) return null;
	return (last + cadenceS * 1000 - now.getTime()) / 1000;
}

/** One image-QC verdict: the detector's name and what it said. */
export interface QcVerdict {
	name: string;
	verdict: string;
	ok: boolean;
}

// The detectors layer4_image writes into its summary, in the order it writes
// them. Read from the summary rather than the payload because the rollup
// carries no payload, only the one-line summary each check formats.
const QC_DETECTORS = ['ext', 'spk', 'ring', 'frozen'] as const;

/**
 * The image-QC detector verdicts inside an L4 summary.
 *
 * A summary reads `cov=31.562% autocorr=0.952 ext=OK spk=OK ring=N/A
 * frozen=OK`. Anything beginning OK passed, including the qualified forms the
 * check emits (OK_LOW_COV, OK_SAME_FRAME); N/A means the detector does not
 * apply to this target, as the range-ring one does not to a mosaic.
 *
 * @param summary The check's summary line, which may be empty.
 * @returns One entry per detector present, in the check's own order.
 */
export function parseImageQc(summary: string | null | undefined): QcVerdict[] {
	if (!summary) return [];
	const out: QcVerdict[] = [];
	for (const name of QC_DETECTORS) {
		const hit = new RegExp(`\\b${name}=([A-Za-z0-9_/]+)`).exec(summary);
		if (!hit) continue;
		const verdict = hit[1];
		out.push({ name, verdict, ok: verdict.startsWith('OK') || verdict === 'N/A' });
	}
	return out;
}

/**
 * The shortest honest label for a set of QC verdicts.
 *
 * "OK" when every detector that applies passed, otherwise the names of the
 * ones that did not, so a row says which detector fired instead of only that
 * one did. An empty list reads as a dash, since no verdicts is different from
 * all of them passing.
 *
 * @param verdicts What parseImageQc returned.
 * @returns A token of at most a few characters.
 */
export function qcLabel(verdicts: readonly QcVerdict[]): string {
	if (verdicts.length === 0) return '—';
	const bad = verdicts.filter((v) => !v.ok);
	return bad.length === 0 ? 'OK' : bad.map((v) => v.name).join(' ');
}

/**
 * The fixed y range a metric is drawn on, or null to autoscale to the window.
 *
 * `headroom` is already normalized to its own budget, so it gets a FIXED 0..1
 * axis and the sparkline stops rescaling. That is the whole point of the
 * metric: under autoscale a steady series and a dead one both collapsed to the
 * baseline (identical pixel for pixel), and a 2% wobble drew the same
 * full-height zigzag as a 6x swing. Anything else keeps the old behaviour.
 */
export function sparklineDomain(metric: string | null): [number, number] | null {
	return metric === 'headroom' ? [0, 1] : null;
}

/**
 * Where to draw the sparkline's warn rule, in the metric's own units, or null
 * for none. 0.2 headroom is the band layer2_backend_radar warns at
 * (`age_s <= silent_s * 0.8`), so the rule marks a real boundary rather than a
 * decorative gridline.
 */
export function sparklineWarnAt(metric: string | null): number | null {
	return metric === 'headroom' ? 0.2 : null;
}

export function stageColor(s: string): string {
	return (
		{
			L0:        'text-[var(--color-info)]',
			L1:        'text-[var(--color-default)]',
			L2:        'text-[var(--color-bright)]',
			L3:        'text-[var(--color-warn)]',
			'L4-T1T2': 'text-[var(--color-critical)]',
			LB1:       'text-[var(--color-bright)]',
			LB2:       'text-[var(--color-bright)]',
			LB3:       'text-[var(--color-bright)]',
			SRV:       'text-[var(--color-default)]'
		}[s] ?? 'text-[var(--color-muted)]'
	);
}
export function stageLabel(s: string): string {
	return (
		{
			L0:        'Connectivity',
			L1:        'Product Freshness',
			L2:        'Radar Scans',
			L3:        'Map Overlays',
			'L4-T1T2': 'Image Quality',
			LB1:       'Backend Products',
			LB2:       'Backend Radar Arrival',
			LB3:       'Backend Processing',
			SRV:       'Servers'
		}[s] ?? s
	);
}
export function stageTechCode(s: string): string {
	return (
		{
			L0:        'L0',
			L1:        'L1',
			L2:        'L2',
			L3:        'L3',
			'L4-T1T2': 'L4',
			LB1:       'LB1',
			LB2:       'LB2',
			LB3:       'LB3',
			SRV:       'SRV'
		}[s] ?? s
	);
}
export function stageTooltip(s: string): string {
	const label = stageLabel(s);
	const code = stageTechCode(s);
	return label === code ? label : `${label} (${code})`;
}

// Per-product human display labels. Source of truth: backend/config.py
// PRODUCTS table. Map the underscored identifiers (qpe_15min, comp_ref,
// fcst_total_precip_cum, …) to the names a scientist actually says out
// loud. Used by prettyCheckLabel for layer1.product.* + layer4.mosaic.*
// and exported standalone for any UI that displays a bare product_id
// (composite menus, push routing filters, etc.).
//
// Anything not in this map falls through to a title-cased
// underscore-replaced version of the id — fine for one-off products.
// These match the map's own picker, in $lib/components/MapView.svelte,
// so a product reads the same in a check name, a push-routing filter
// and the corner of the pane showing it. They differ from the picker's
// only in carrying their group, since nothing groups them here.
const PRODUCT_LABELS: Record<string, string> = {
	qpe_15min:             'Rain Accumulation · 15 min',
	qpe_1hr:               'Rain Accumulation · 1 hour',
	precip_rate_radar:     'Rain Rate (radar)',
	comp_ref:              'Reflectivity · Composite',
	comp_now:              'Reflectivity · Nowcast',
	fcst_total_precip:     'Forecast Rain · hourly',
	fcst_total_precip_cum: 'Forecast Rain · cumulative',
	fcst_precip_rate:      'Forecast Rain Rate',
	fcst_temp:             'Forecast Temperature',
	water_level:           'Water Level (CoSMoS)',
	water_depth:           'Water Depth (CoSMoS)',
	max_water_level:       'Max Water Level (CoSMoS)',
	max_water_depth:       'Max Water Depth (CoSMoS)'
};

// Friendly names for L0 site checks + L1 vector overlays + L1 streams.
// Keys are the trailing `target` slug; full mapping kept separate from
// product names so we don't conflate radar imagery products with
// site/stream/overlay assets.
const L0_TARGET_LABELS: Record<string, string> = {
	tls_cert:                  'TLS certificate',
	origin_alive:              'Origin reachable',
	'origin-episode':          'Upstream slow episode',
	'origin-latency':          'Upstream latency canary',
	public:                    'Public dashboard page',
	root_notfound:             'Root URL (404 check)',
	website_public:            'Public dashboard page',
	website_root_notfound:     'Root URL (404 check)',
	// Sentinel-* labels surface OUR infrastructure separately from the
	// monitored upstream. "Sentinel Internet" = can we reach the public
	// internet at all; "Sentinel DNS" = can our resolver translate
	// hostnames. Split out 2026-05-19 so radarca outages don't confuse
	// upstream-side problems with our own.
	internet:                  'Sentinel Internet',
	dns:                       'Sentinel DNS'
};
// Radome's checks, by the last segment of the id, mirroring check_labels.py.
const RADOME_LABELS: Record<string, string> = {
	reach:      'health endpoint',
	status:     'status document',
	storage:    'data storage',
	db:         'database',
	catalog:    'catalog',
	mail:       'mail',
	backups:    'backups',
	disk:       'disk',
	logins:     'sign-ins',
	downloads:  'downloads'
};
const VECTOR_TARGET_LABELS: Record<string, string> = {
	flowlines:        'Stream flowlines',
	watersheds:       'Watersheds',
	station_markers:  'Station markers',
	stations:         'Stations'
};
const STREAM_TARGET_LABELS: Record<string, string> = {
	stream:        'Stream gauges (live)',
	stream_csv:    'Stream gauges (CSV)',
	stream_fcst:   'Stream gauges (forecast)'
};

export function productLabel(productId: string): string {
	return PRODUCT_LABELS[productId] ?? titleCase(productId.replaceAll('_', ' '));
}

// Category map for the Live page's Products section. Mirrors the upstream
// radarca layout: radar-derived imagery, atmospheric forecast (Forecast
// suite), CoSMoS hydro (water level/depth from the Coastal Storm Modeling
// System), and a placeholder for National Water Model — radarca doesn't
// expose any NWM products today but the category is reserved so future
// products surface in the right place.
export type ProductCategory = 'radar' | 'forecast' | 'cosmos' | 'nwm' | 'other';
export const PRODUCT_CATEGORY_ORDER: ProductCategory[] = [
	'radar', 'forecast', 'cosmos', 'nwm', 'other'
];
export const PRODUCT_CATEGORY_LABEL: Record<ProductCategory, string> = {
	radar:     'Radar Data',
	forecast:  'Atmospheric Forecast',
	cosmos:    'CoSMoS Data',
	nwm:       'National Water Model',
	other:     'Other'
};
const PRODUCT_CATEGORIES: Record<string, ProductCategory> = {
	qpe_15min:             'radar',
	qpe_1hr:               'radar',
	precip_rate_radar:     'radar',
	comp_ref:              'radar',
	comp_now:              'radar',

	fcst_total_precip:     'forecast',
	fcst_total_precip_cum: 'forecast',
	fcst_precip_rate:      'forecast',
	fcst_temp:             'forecast',

	water_level:           'cosmos',
	water_depth:           'cosmos',
	max_water_level:       'cosmos',
	max_water_depth:       'cosmos',
	// The model driver's cycle manifest, read by the two layer1.model.*
	// checks. It says whether the run that makes the four products above
	// finished, so it belongs beside them rather than under Other.
	cosmos:                'cosmos',

	// Stream Reach feeds sourced from the National Water Model on
	// radarca. flowlines + watersheds are vector overlays; stream
	// (live) + stream_csv are the gauge data feeds. Confirmed
	// 2026-05-18 with the maintainer — these all derive from NWM.
	flowlines:             'nwm',
	watersheds:            'nwm',
	stream:                'nwm',
	stream_csv:            'nwm',
	stream_forecast:       'nwm',
	stream_observed:       'nwm'
};

export function productCategory(productId: string): ProductCategory {
	return PRODUCT_CATEGORIES[productId] ?? 'other';
}

/**
 * The key that puts readings in one row of the Products rail.
 *
 * A product check and its filesystem mirror share a target, and the target
 * is what pairs them. Any other check keys on its own id, because two of
 * them can share a target with no mirror between them. Both CoSMoS manifest
 * checks target `cosmos`, and keyed by target the second overwrote the
 * first, leaving one row for two checks.
 *
 * @param checkId The check's id.
 * @param target Its target.
 * @returns The row key.
 */
export function productRowKey(checkId: string, target: string): string {
	return checkId.startsWith('layer1.product.') || checkId.startsWith('layer1.backend.')
		? target
		: checkId;
}

/**
 * The name a Products rail row carries.
 *
 * A filesystem product reading is named for its product alone, since
 * prettyCheckLabel's "· backend" suffix is wrong in a row whose source
 * cells already say which side read it. Every other check takes
 * prettyCheckLabel's name, the one the timeline and alerts use.
 *
 * @param checkId The id of the reading the row is named from.
 * @param target Its target.
 * @returns The name.
 */
export function productRowLabel(checkId: string, target: string): string {
	return checkId.startsWith('layer1.backend.')
		? productLabel(target)
		: prettyCheckLabel(checkId, target);
}

// Turn a check_id + target into something a non-engineer can read at a glance.
// We special-case the major check families; everything else falls back to a
// cleaned-up version of the target.
export function prettyCheckLabel(checkId: string, target: string): string {
	const tDash = target.replaceAll('_', ' ');
	if (checkId.startsWith('layer0.tls.'))           return 'TLS certificate';
	if (checkId === 'layer0.origin.episode')         return 'Upstream slow episode';
	if (checkId === 'layer0.origin.latency')         return 'Upstream latency canary';
	if (checkId.startsWith('layer0.origin.'))        return 'Origin reachable';
	if (checkId.startsWith('layer0.website.public')) return 'Public dashboard page';
	if (checkId.startsWith('layer0.website.root'))   return 'Root URL (404 check)';
	if (checkId.startsWith('layer0.net.internet'))   return 'Sentinel Internet';
	if (checkId.startsWith('layer0.net.dns'))        return 'Sentinel DNS';
	// Before the generic layer0. branch, whose target table would name all
	// ten checks "Radome".
	if (checkId.startsWith('layer0.radome.')) {
		const aspect = checkId.slice(checkId.lastIndexOf('.') + 1);
		return `Radome · ${RADOME_LABELS[aspect] ?? aspect.replaceAll('_', ' ')}`;
	}
	if (checkId.startsWith('layer0.'))             return L0_TARGET_LABELS[target] ?? titleCase(tDash);
	if (checkId.startsWith('layer1.product.'))       return productLabel(target);
	if (checkId.startsWith('layer1.backend.'))       return `${productLabel(target)} · backend`;
	// The CoSMoS cycle manifest, mirroring check_labels.py.
	if (checkId === 'layer1.model.cycle')            return 'CoSMoS · cycle outcome';
	if (checkId === 'layer1.model.manifest')         return 'CoSMoS · cycle manifest age';
	if (checkId === 'layer1.flow.forecast')          return 'Stream gauges · forecast file';
	if (checkId === 'layer1.flow.observed')          return 'Stream gauges · observations file';
	if (checkId.startsWith('layer1.stream.'))        return STREAM_TARGET_LABELS[target] ?? `Stream · ${titleCase(tDash)}`;
	if (checkId.startsWith('layer1.vector.'))        return VECTOR_TARGET_LABELS[target] ?? `Overlay · ${titleCase(tDash)}`;
	if (checkId.startsWith('layer2.radar.'))         return target;            // XSCV / CBAND — keep radar IDs as-is
	// Both fleet correlation checks, BEFORE the layer2.backend. branch they
	// would otherwise fall into. The backend one did, and rendered as
	// "radar-fleet · backend" — a correlation verdict labelled as an arrival
	// reading, which is the one thing it is not.
	if (checkId === BACKEND_FLEET_CHECK_ID)          return 'Radar fleet · correlation';
	if (checkId === FLEET_CHECK_ID)                  return 'X-band fleet · correlation';
	if (checkId.startsWith('layer2.backend.'))       return `${target} · backend`;
	// LB3, BEFORE the generic layer3. branch. First match wins, and that
	// branch was written for the overlay-parity check: it caught
	// layer3.composite.* and layer3.backend.drops and labelled them
	// "Reconcile · …", which describes nothing either of them does. A
	// participation check reports whether a radar is IN the composite and how
	// stale its contribution was.
	//
	// The label stays the same whichever source answered. "in composite"
	// versus "offered to composite" is carried by the SUMMARY, where it
	// belongs — a row whose label changed when the receipt fallback engaged
	// would read as a different check rather than a weaker reading.
	// "composite input", NOT "in composite". A label must name the ASPECT
	// being watched, never assert a verdict about it — every other label here
	// names a subject ("TLS certificate", "Origin reachable", "XEBY ·
	// backend"). An asserting label contradicts itself on a failing row: a red
	// dot beside the words "in composite" states the opposite of the verdict,
	// which is the same class of error as the "Overlay reconcile" label this
	// replaced. The verdict belongs in the summary, where it changes with the
	// result.
	if (checkId.startsWith('layer3.composite.'))     return `${target} · composite input`;
	// Also before the generic branch, and distinct from the line above it: the
	// two sit next to each other in the same radar group and watch adjacent
	// stages — what is STAGED for the composite to read, and what the
	// composite then used. A reader has to tell them apart at a glance, so
	// they do not share a noun.
	if (checkId.startsWith('layer3.input.'))         return `${target} · staged for composite`;
	if (checkId === 'layer3.echo.fleet')             return 'Radars · echo in rain';
	if (checkId.startsWith('layer3.echo.'))          return `${target} · echo in rain`;
	// "QPE producer", not "DROPS producer": DROPS is the directory name and
	// QPE is what the script produces. Also the string the Site rail already
	// used, so the same check no longer has two names in one app.
	if (checkId === 'layer3.backend.drops')          return 'QPE producer';
	if (checkId.startsWith('layer3.'))               return `Reconcile · ${productLabel(target)}`;
	if (checkId.startsWith('layer4.xband.'))         return target;            // radar IDs
	if (checkId.startsWith('layer4.'))               return productLabel(target);
	return titleCase(tDash);
}
function titleCase(s: string): string {
	return s.replace(/\b\w/g, (c) => c.toUpperCase());
}

/**
 * Pick a sparkline display window from a check's cadence. Targets ~30
 * cadence intervals visible at once, snapped to a natural unit so the
 * label reads sensibly. The label is suitable for inline rendering as
 * "N/{label}" — e.g. "16/h" or "0/6h". Used by Sparkline.svelte so the
 * window auto-adapts: products at 30s cadence get a 30-min window,
 * forecast products at 30m cadence get a multi-hour window, etc.
 */
export function windowFromCadence(cadenceS: number | undefined | null): { ms: number; label: string } {
	const c = cadenceS && cadenceS > 0 ? cadenceS : 60;
	const targetMin = (c * 30) / 60;
	// Ordered ascending. First entry whose minutes >= target wins.
	const choices: [number, string][] = [
		[30, '30m'], [60, 'h'], [120, '2h'], [180, '3h'], [360, '6h'], [720, '12h']
	];
	for (const [mins, label] of choices) {
		if (mins >= targetMin) return { ms: mins * 60_000, label };
	}
	return { ms: 720 * 60_000, label: '12h' };
}

export function severityChip(s: string): string {
	const base = 'px-1 py-0 text-[12px] uppercase tracking-wider rounded-sm border';
	const v =
		{
			info: 'text-[var(--color-info)] border-[var(--color-info)]/40',
			warn: 'text-[var(--color-warn)] border-[var(--color-warn)]/40',
			critical: 'text-[var(--color-critical)] border-[var(--color-critical)]/50'
		}[s] ?? 'text-[var(--color-muted)] border-[var(--color-muted)]/40';
	return `${base} ${v}`;
}
