/**
 * Live refresh of the timeline grid.
 *
 * Run:  node validation_tests/js/run_timeline_refresh.mjs
 *
 * A refresh that asks for too little leaves a gap between the old columns and
 * the new ones, and nothing on the page shows that it is there. The main test
 * here drives a grid through many clocks and compares it with a full load.
 */
export async function runTests(mod, api) {
	const { fetchNewest, mergeNewest } = mod;
	const failures = [];
	const check = (label, cond, detail = '') => {
		console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? '  — ' + detail : ''}`);
		if (!cond) failures.push(label);
	};

	const GRAIN_S = 300;
	const iso = (s) => new Date(s * 1000).toISOString().replace('.000Z', '+00:00');

	/** A server that puts the time of the request into the newest bucket. */
	const server = (now) => {
		const asked = [];
		const page = async (limit) => {
			asked.push(limit);
			const until = Math.ceil(now / GRAIN_S) * GRAIN_S;
			const buckets = Array.from({ length: limit }, (_, i) => {
				const start = until - (i + 1) * GRAIN_S;
				// A finished bucket always reads the same, and a filling one by its age.
				const n = Math.min(GRAIN_S, now - start);
				return { ts: iso(start), cells: { 'a|b': { status: 'pass', n } } };
			});
			return { bucket: '5m', bucket_s: GRAIN_S, buckets, older_cursor: null };
		};
		return { page, asked };
	};

	const T0 = 1_800_000_000;
	const PAGE = 40;

	/** Load a grid at T0+a, refresh it at T0+b, and return both with the requests made. */
	const refresh = async (a, b) => {
		const held = (await server(T0 + a).page(PAGE)).buckets;
		const later = server(T0 + b);
		const got = await fetchNewest(held[0].ts, PAGE, later.page);
		return { held, asked: later.asked, grid: got && mergeNewest(held, got.buckets) };
	};

	{
		const { asked, grid, held } = await refresh(100, 130);
		check('a refresh inside the same bucket asks for two buckets once',
			asked.length === 1 && asked[0] === 2, JSON.stringify(asked));
		check('and adds no column', grid.length === held.length);
		check('and updates the filling bucket', grid[0].cells['a|b'].n === 130);
	}
	{
		const { asked, grid, held } = await refresh(290, 320);
		check('a bucket boundary still takes one request', asked.length === 1);
		check('and adds one column', grid.length === held.length + 1);
		check('and completes the bucket that was filling', grid[1].cells['a|b'].n === GRAIN_S);
	}
	{
		// Any gap must end in a grid equal to a full load, or in a reload.
		let wrong = 0, most = 0, reloads = 0;
		for (let a = 1; a <= 600; a += 37) {
			for (let gap = 0; gap <= 45 * GRAIN_S; gap += 61) {
				const { asked, grid } = await refresh(a, a + gap);
				most = Math.max(most, asked.length);
				if (grid === null) {
					reloads++;
					if (gap < (PAGE - 3) * GRAIN_S) wrong++;
					continue;
				}
				const full = (await server(T0 + a + gap).page(grid.length)).buckets;
				if (JSON.stringify(grid) !== JSON.stringify(full)) wrong++;
			}
		}
		check('a refreshed grid equals a full load at any gap', wrong === 0, `${wrong} differ`);
		check('a refresh takes at most two requests', most === 2, String(most));
		check('a grid more than a page behind is reloaded', reloads > 0, `${reloads} reloads`);
	}
	{
		// A server clock that stepped back must not add columns.
		const { grid, held } = await refresh(900, 100);
		check('an older page adds nothing', grid.length === held.length && grid[0].ts === held[0].ts);
	}
	{
		// Older columns loaded while the refresh was in flight stay in the grid.
		const held = (await server(T0 + 100).page(PAGE)).buckets;
		const fresh = await fetchNewest(held[0].ts, PAGE, server(T0 + 400).page);
		const longer = (await server(T0 + 100).page(PAGE + 10)).buckets;
		check('columns added meanwhile are kept',
			mergeNewest(longer, fresh.buckets).length === PAGE + 11);
	}
	{
		// The computer sleeps for an hour between the two requests.
		const held = (await server(T0 + 100).page(PAGE)).buckets;
		const before = server(T0 + 100 + 4 * GRAIN_S), after = server(T0 + 3700);
		const got = await fetchNewest(held[0].ts, PAGE, (n) => (n === 2 ? before : after).page(n));
		check('a refresh that falls short of the grid is a reload', got === null);
	}
	{
		const saved = globalThis.fetch;
		const seen = [];
		globalThis.fetch = (_, { signal }) => new Promise((_ok, no) => {
			seen.push(signal);
			if (signal.aborted) no(new Error('aborted'));
			signal.addEventListener('abort', () => no(new Error('aborted')));
		});
		const ended = (p) => p.then(() => 'answered', (e) => e.message);
		const view = new AbortController();
		const flying = ended(api.timeline('1d', 90, view.signal));
		check('a request starts uncancelled', seen[0].aborted === false);
		view.abort();
		check('cancelling the view cancels its request', (await flying) === 'aborted');
		check('a cancelled view starts nothing new',
			(await ended(api.timeline('1d', 90, view.signal))) === 'aborted' && seen[1].aborted);
		globalThis.fetch = saved;
	}
	{
		let raised = false;
		try {
			await fetchNewest(iso(T0), PAGE, async () => { throw new Error('down'); });
		} catch { raised = true; }
		check('a failed request is the caller\'s to handle', raised);
	}

	console.log(failures.length ? `\n${failures.length} FAILED` : '\nall passed');
	return failures.length ? 1 : 0;
}
