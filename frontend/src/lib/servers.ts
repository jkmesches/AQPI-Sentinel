/**
 * Server vitals behind the login: the two API calls, and how readings become charts.
 *
 * Readings are named by the script on the servers, and it may add names at any time. The known
 * ones are grouped and worded below, and any other still gets a chart of its own from its name.
 */
import { highestOf } from '$lib/vitalsChart';

export type ServerState = 'pass' | 'warn' | 'fail' | 'skip';

/** One server with its newest row, from `GET /api/vitals/servers`. */
export interface ServerInfo {
	readonly number: number;
	readonly name: string;
	readonly state: ServerState;
	readonly summary: string;
	/** What exactly is wrong, such as the disk. Empty when nothing is. */
	readonly detail: string;
	readonly received_at: string | null;
	/** How far the server's clock was ahead of Sentinel's, seconds. */
	readonly clock_offset_s: number | null;
	readonly script: string | null;
	readonly first_at: string | null;
	readonly newest: {
		readonly t: string;
		readonly n: number;
		readonly boot_id: string | null;
		readonly data: Readonly<Record<string, unknown>>;
	} | null;
}

export interface ServerList {
	readonly now: string;
	readonly servers: readonly ServerInfo[];
	/** What is wrong with the setting that names the servers. */
	readonly problems: readonly string[];
}

export interface Series {
	readonly path: readonly string[];
	readonly mean: readonly (number | null)[];
	readonly peak: readonly (number | null)[];
}

/** One server's plot, from `GET /api/vitals/servers/{number}/series`. */
export interface Plot {
	readonly number: number;
	readonly name: string;
	readonly start: string;
	readonly end: string;
	readonly step_s: number;
	readonly count: number;
	readonly source: 'minutes' | 'averages';
	readonly series: readonly Series[];
	readonly blocked: readonly { name: string; peak: number; at: string }[];
	readonly boots: readonly string[];
}

export interface Line {
	readonly name: string;
	/** Which series color it has, from 0. */
	readonly slot: number;
	readonly mean: readonly (number | null)[];
	readonly peak: readonly (number | null)[];
}

export interface Chart {
	readonly id: string;
	readonly title: string;
	readonly unit: string;
	/** The top of the axis when the reading has one, such as 100 for a percentage. */
	readonly top: number | null;
	readonly lines: readonly Line[];
}

export interface Section {
	readonly id: string;
	readonly title: string;
	/** The disks, mounts, or cards in it, for the picker. Empty for the server's own readings. */
	readonly items: readonly string[];
	/** How many of the items are not drawn. */
	readonly hidden: number;
	readonly charts: readonly Chart[];
}

/** Thrown when the API answers with an error, so a page can tell a missing login from a fault. */
export class ServersError extends Error {
	constructor(
		readonly status: number,
		message: string
	) {
		super(message);
	}
}

/** The periods a plot can cover, hours. */
export const RANGES = [
	{ hours: 1, label: '1h' },
	{ hours: 6, label: '6h' },
	{ hours: 24, label: '24h' },
	{ hours: 168, label: '7d' },
	{ hours: 720, label: '30d' },
	{ hours: 2160, label: '90d' }
] as const;

/** As many lines as there are series colors in app.css. */
export const MAX_LINES = 5;

/** The server's own readings that share a chart, in the order they are drawn. */
const VALUE_CHARTS: readonly { title: string; names: Readonly<Record<string, string>> }[] = [
	{ title: 'Load', names: { load1: 'load' } },
	{
		title: 'CPU',
		names: {
			cpu_user_pct: 'user',
			cpu_system_pct: 'system',
			cpu_iowait_pct: 'waiting on disk',
			cpu_steal_pct: 'stolen'
		}
	},
	{ title: 'Memory', names: { mem_used_pct: 'memory', swap_used_pct: 'swap' } },
	{ title: 'Unwritten data', names: { mem_dirty_mb: 'dirty', mem_writeback_mb: 'being written' } },
	{ title: 'Blocked tasks', names: { blocked: 'blocked' } },
	{ title: 'NFS server calls', names: { nfsd_calls_s: 'calls' } },
	{
		title: 'NFS server throughput',
		names: { nfsd_read_mb_s: 'read', nfsd_write_mb_s: 'written' }
	}
];

/** Readings that hardly change, listed as facts on the page and not plotted. */
const FACTS = new Set(['cores', 'mem_total_mb', 'uptime_s']);
/** The ending of a count of devices, sent when a server has more of them than fit in a row. */
const COUNTED = '_seen';

const SECTION_TITLES: Readonly<Record<string, string>> = {
	filesystems: 'Filesystems',
	disks: 'Disks',
	nfs: 'NFS mounts',
	network: 'Network',
	pools: 'ZFS pools',
	zfs: 'ZFS'
};
const SECTION_ORDER = ['filesystems', 'disks', 'nfs', 'network'];

const TITLES: Readonly<Record<string, string>> = {
	used_pct: 'Space used',
	inodes_pct: 'Inodes used',
	busy_pct: 'Time busy',
	queue: 'Requests queued',
	read_ms: 'Read delay',
	write_ms: 'Write delay',
	rtt_ms: 'Server response time',
	queue_ms: 'Wait before sending',
	total_ms: 'Total time per operation',
	ops_s: 'Operations',
	read_mb_s: 'Read',
	write_mb_s: 'Written',
	rx_mb_s: 'Received',
	tx_mb_s: 'Sent',
	retrans_total: 'Retransmits',
	timeouts_total: 'Timeouts',
	errors_total: 'Errors',
	drops_total: 'Dropped packets',
	waiting: 'Requests without an answer',
	free_gb: 'Space free',
	tcp_retrans_total: 'TCP retransmits'
};

/** A name's ending, and the unit it stands for. The first match wins. */
const UNITS: readonly (readonly [string, string])[] = [
	['_mb_s', 'MB/s'],
	['_pct', '%'],
	['_ms', 'ms'],
	['_total', 'per min'],
	['_mb', 'MB'],
	['_gb', 'GB'],
	['_s', 'per s']
];

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
	const limit = AbortSignal.timeout(25_000);
	const r = await fetch(path, { signal: signal ? AbortSignal.any([signal, limit]) : limit });
	if (!r.ok) throw new ServersError(r.status, `HTTP ${r.status}`);
	return (await r.json()) as T;
}

/** Fetch the servers with their newest readings. Throws ServersError on an HTTP error. */
export function fetchServers(signal?: AbortSignal): Promise<ServerList> {
	return get('/api/vitals/servers', signal);
}

/**
 * Fetch one server's plot. Throws ServersError on an HTTP error.
 *
 * @param number The server's number.
 * @param hours The length of the period.
 * @param until Its end as an ISO time, or null for now.
 * @param signal Aborts the request when the page no longer wants it.
 */
export function fetchPlot(
	number: number,
	hours: number,
	until: string | null,
	signal?: AbortSignal
): Promise<Plot> {
	const query = new URLSearchParams({ hours: String(hours) });
	if (until) query.set('until', until);
	return get(`/api/vitals/servers/${number}/series?${query}`, signal);
}

/** The unit a reading's name stands for, or an empty string for a count. */
export function unitOf(name: string): string {
	return UNITS.find(([ending]) => name.endsWith(ending))?.[1] ?? '';
}

/** A table's entry, without what each object inherits, since a reading may be named `toString`. */
function named(table: Readonly<Record<string, string>>, name: string): string | undefined {
	return Object.hasOwn(table, name) ? table[name] : undefined;
}

/** A chart's title for a reading, from the table or from its name. */
export function titleOf(name: string): string {
	const known = named(TITLES, name);
	if (known) return known;
	const ending = UNITS.find(([e]) => name.endsWith(e))?.[0] ?? '';
	const words = name.slice(0, name.length - ending.length).replaceAll('_', ' ').trim() || name;
	return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A reading's number: itself, or the maximum of a mean and maximum. Null for anything else. */
export function peakOf(value: unknown): number | null {
	const v: unknown = Array.isArray(value) ? value[1] : value;
	return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/** A reading's average: itself, or the first of a mean and maximum. Null for anything else. */
export function meanOf(value: unknown): number | null {
	return peakOf(Array.isArray(value) ? value[0] : value);
}

/** One group of a row as a record, empty when the row doesn't have it. */
export function groupOf(
	data: Readonly<Record<string, unknown>>,
	name: string
): Record<string, unknown> {
	const group = data[name];
	return group && typeof group === 'object' && !Array.isArray(group)
		? (group as Record<string, unknown>)
		: {};
}

/**
 * The item with the largest value of a reading, such as the fullest filesystem.
 *
 * @returns Its name and value, or null when no item has the reading.
 */
export function worstItem(
	data: Readonly<Record<string, unknown>>,
	group: string,
	reading: string
): { name: string; value: number } | null {
	let worst: { name: string; value: number } | null = null;
	const items = groupOf(data, group);
	for (const name of Object.keys(items)) {
		const value = peakOf(groupOf(items, name)[reading]);
		if (value !== null && (worst === null || value > worst.value)) worst = { name, value };
	}
	return worst;
}

const URGENCY: readonly ServerState[] = ['fail', 'warn', 'skip', 'pass'];

/** The servers with a problem first, then by number. */
export function byUrgency(servers: readonly ServerInfo[]): ServerInfo[] {
	const rank = (s: ServerInfo) => URGENCY.indexOf(s.state);
	return [...servers].sort((a, b) => rank(a) - rank(b) || a.number - b.number);
}

/** How old a reading may be and still count as current. The public check fails at the same age. */
export const CURRENT_MS = 10 * 60_000;

/** The age of a server's newest readings in ms when they are too old to be current, or null. */
export function staleAge(server: ServerInfo, now: string): number | null {
	if (!server.newest) return null;
	const age = Date.parse(now) - Date.parse(server.newest.t);
	return age > CURRENT_MS ? age : null;
}

/** A number with about three digits, and its unit. */
export function showValue(value: number | null | undefined, unit = ''): string {
	if (value === null || value === undefined) return '—';
	const size = Math.abs(value);
	const digits = size === 0 || size >= 100 ? 0 : size >= 10 ? 1 : 2;
	const text = value.toLocaleString('en-US', { maximumFractionDigits: digits });
	if (value !== 0 && Number(value.toFixed(digits)) === 0) return `<0.01${gap(unit)}`;
	return `${text}${gap(unit)}`;
}

function gap(unit: string): string {
	return unit === '' || unit === '%' ? unit : ` ${unit}`;
}

/**
 * Arrange a plot's series into sections of charts.
 *
 * The server's own readings come first, then one section per group with a chart per reading and a
 * line per item.
 *
 * @param series The plot's series.
 * @param picked The item shown alone in a section, by section id.
 */
export function sections(
	series: readonly Series[],
	picked: Readonly<Record<string, string>> = {}
): Section[] {
	const isOwn = (s: Series) => s.path.length === 2 && s.path[0] === 'values';
	const own = series.filter(isOwn);
	const out: Section[] = [];
	if (own.length) {
		out.push({ id: 'values', title: 'System', items: [], hidden: 0, charts: valueCharts(own) });
	}
	const groups = new Map<string, Series[]>();
	for (const s of series) {
		if (!isOwn(s)) addTo(groups, s.path[0] ?? '', s);
	}
	const rank = (id: string) => (SECTION_ORDER.indexOf(id) + 1 || SECTION_ORDER.length + 1);
	const ids = [...groups.keys()].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
	for (const id of ids) out.push(groupSection(id, groups.get(id) ?? [], picked));
	return out;
}

function addTo<T>(lists: Map<string, T[]>, key: string, value: T): void {
	const list = lists.get(key);
	if (list) list.push(value);
	else lists.set(key, [value]);
}

/** The name of a reading's item, unique even when a name in it holds the separator. */
function itemOf(s: Series): string {
	const names = s.path.slice(1, -1);
	const plain = !names.some((n) => n.includes(' · '));
	return (plain ? names : names.map((n) => JSON.stringify(n))).join(' · ');
}

function valueCharts(own: readonly Series[]): Chart[] {
	const byName = new Map(own.map((s) => [s.path[1] ?? '', s]));
	const charts: Chart[] = [];
	for (const { title, names } of VALUE_CHARTS) {
		const found = Object.keys(names).filter((n) => byName.has(n));
		const first = found[0];
		if (first === undefined) continue;
		const lines = found.map((n) => lineOf(names[n] ?? n, byName.get(n)));
		charts.push(chartOf(`values/${title}`, title, unitOf(first), numbered(lines)));
		for (const n of found) byName.delete(n);
	}
	// The kernel defines "all tasks stalled on the CPU" as zero for a whole machine.
	byName.delete('psi_cpu_full_pct');
	const pressure = [...byName.keys()].filter((n) => n.startsWith('psi_') && n.endsWith('_pct'));
	if (pressure.length) {
		const lines = pressure
			.sort()
			.map((n) => lineOf(n.slice(4, -4).replaceAll('_', ' '), byName.get(n)));
		charts.push(chartOf('values/pressure', 'Time stalled', '%', numbered(lines)));
		for (const n of pressure) byName.delete(n);
	}
	for (const [name, s] of [...byName].sort(([a], [b]) => a.localeCompare(b))) {
		if (FACTS.has(name) || name.endsWith(COUNTED)) continue;
		charts.push(chartOf(`values/${name}`, titleOf(name), unitOf(name), [lineOf(titleOf(name), s)]));
	}
	return charts;
}

function groupSection(
	group: string,
	series: readonly Series[],
	picks: Readonly<Record<string, string>>
): Section {
	// Apart from the id of the server's own readings, whatever a group is named.
	const id = `group/${group}`;
	const picked = picks[id] ?? '';
	// The empty name stands for the group's own readings, which it may have beside its items'.
	const all = [...new Set(series.map(itemOf))].sort();
	const items = all.filter(Boolean);
	const shown = items.includes(picked) ? picked : '';
	const byReading = new Map<string, Series[]>();
	for (const s of series) {
		if (shown && itemOf(s) !== shown) continue;
		addTo(byReading, s.path[s.path.length - 1] ?? '', s);
	}
	// One choice for the whole section, so an item is in all of its charts, in one color.
	const drawn = shown ? [shown] : busiest([...byReading.values()], all);
	const known = Object.keys(TITLES);
	const rank = (reading: string) => (known.indexOf(reading) + 1 || known.length + 1);
	const charts = [...byReading]
		.sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b))
		.map(([reading, found]) => {
			const lines = drawn.flatMap((item, slot) => {
				const s = found.find((f) => itemOf(f) === item);
				return s ? [{ ...lineOf(item || titleOf(reading), s), slot }] : [];
			});
			return chartOf(`${id}/${reading}`, titleOf(reading), unitOf(reading), lines);
		})
		.filter((chart) => chart.lines.length > 0);
	const hidden = shown ? 0 : all.length - drawn.length;
	const title = named(SECTION_TITLES, group) ?? titleOf(group);
	return { id, title, items, hidden, charts };
}

/**
 * The items to draw when a section has more than fit: the ones that come closest to the highest
 * value of each reading, over all the readings together.
 */
function busiest(
	readings: readonly (readonly Series[])[],
	items: readonly string[]
): string[] {
	if (!items.length) return [''];
	if (items.length <= MAX_LINES) return [...items];
	const score = new Map<string, number>();
	for (const found of readings) {
		const tops = found.map((s) => Math.max(highestOf([s.peak]), highestOf([s.mean])));
		const highest = Math.max(...tops);
		if (highest <= 0) continue;
		found.forEach((s, i) => {
			const item = itemOf(s);
			score.set(item, (score.get(item) ?? 0) + (tops[i] ?? 0) / highest);
		});
	}
	const kept = [...items]
		.sort((a, b) => (score.get(b) ?? 0) - (score.get(a) ?? 0) || a.localeCompare(b))
		.slice(0, MAX_LINES);
	return items.filter((item) => kept.includes(item));
}

function lineOf(name: string, s: Series | undefined): Line {
	return { name, slot: 0, mean: s?.mean ?? [], peak: s?.peak ?? [] };
}

function chartOf(id: string, title: string, unit: string, lines: readonly Line[]): Chart {
	return { id, title, unit, top: unit === '%' ? 100 : null, lines };
}

/** Give a chart's own lines the colors in order. */
function numbered(lines: readonly Line[]): Line[] {
	return lines.slice(0, MAX_LINES).map((l, slot) => ({ ...l, slot }));
}
