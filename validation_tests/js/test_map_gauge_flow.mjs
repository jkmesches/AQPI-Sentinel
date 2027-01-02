// Fetching a gauge's flow for its popup: what is asked for, and that the older
// forecast neither delays nor breaks the chart.
//
// Run:  node validation_tests/js/run_map_gauge_flow.mjs

const HOUR = 3600000;
const NOW = Date.UTC(2027, 0, 1, 8, 20);

const column = (t) => new Date(t).toISOString().replace(/T(\d\d):(\d\d).*/, '-$1$2');

/** A reply with hourly values from a time on, in the shape the backend returns. */
function series(from, count, value, over = {}) {
  const hours = Array.from({ length: count }, (_, i) => from + i * HOUR);
  return { headers: ['COMID', ...hours.map(column)],
    values: ['1', ...hours.map(() => String(value))], ...over };
}

/** Answer like the archive does at NOW, with the run 18 hours back. */
const archive = (kind, ts) => (kind === 'observed'
  ? series(NOW - 20 * 60000 - 24 * HOUR, 25, 5, { status: 'ok' })
  : ts === '20261231_14'
    ? series(Date.UTC(2026, 11, 31, 15), 18, 7, { init_hour: '20261231_14' })
    : series(Date.UTC(2027, 0, 1, 6), 18, 6, { init_hour: '20270101_05' }));

export async function runTests(mod) {
  const { showGaugeFlow, utcHourString } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  /** A fetch that answers through a function, and notes what was asked. */
  const fetcher = (answer) => {
    const asked = [];
    const get = async (url, init) => {
      if (!(init?.signal instanceof AbortSignal)) failures.push('a request without a time limit');
      const q = new URLSearchParams(url.split('?')[1]);
      asked.push(`${q.get('kind')} ${q.get('ts')}`);
      const body = await answer(q.get('kind'), q.get('ts'), q);
      return body === null ? { ok: false, status: 502 } : { ok: true, json: async () => body };
    };
    return { get, asked };
  };
  /** A popup slot that remembers each thing written into it. */
  const slot = () => {
    const writes = [];
    return { writes, set innerHTML(html) { writes.push(html); } };
  };
  const show = async (gauge, observed, answer) => {
    const { get, asked } = fetcher(answer);
    const el = slot();
    await showGaugeFlow({ comid: '1', siteNo: '2', ...gauge }, observed, () => el,
      { fetcher: get, now: NOW });
    return { asked, writes: el.writes, last: el.writes.at(-1) ?? '' };
  };

  console.log('the hours are UTC:');
  check('an hour', utcHourString(NOW) === '20270101_08', utcHourString(NOW));
  check('the day before', utcHourString(NOW - 9 * HOUR) === '20261231_23');

  console.log('\na river with observations gets all three lines:');
  const river = await show({ kind: 'river' }, true, archive);
  check('the forecast of now and of 18 hours ago are asked for',
    river.asked.sort().join() === 'forecast 20261231_14,forecast 20270101_08,observed 20270101_08',
    river.asked.join());
  check('the older one is drawn', river.last.includes('class="gc-prev"')
    && river.last.includes('forecast 18 h ago'));
  check('...with the other two', river.last.includes('class="gc-obs"')
    && river.last.includes('class="gc-fcst"'));

  // radarca answers by reach, and its reply need not name the run.
  const radarca = await show({ kind: 'river' }, true, (kind, ts) => {
    const { headers, values } = archive(kind, ts);
    return { headers, values };
  });
  check('so does a deployment that reads radarca', radarca.last.includes('class="gc-prev"')
    && radarca.last.includes('forecast 18 h ago'));

  console.log('\nthe older forecast is only for a chart that can use it:');
  const alone = await show({ kind: 'river' }, false, archive);
  check('without observations it is not asked for', alone.asked.join() === 'forecast 20270101_08',
    alone.asked.join());
  check('...nor drawn', !alone.last.includes('gc-prev') && alone.last.includes('gc-fcst'));
  const canal = await show({ kind: 'canal' }, true, archive);
  check('a canal has no forecast, old or new', canal.asked.join() === 'observed 20270101_08'
    && !canal.last.includes('forecast'), canal.asked.join());

  console.log('\na slow older forecast does not hold the chart back:');
  {
    let release;
    const held = new Promise((resolve) => { release = resolve; });
    const { get } = fetcher(async (kind, ts) => {
      if (ts === '20261231_14') await held;
      return archive(kind, ts);
    });
    const el = slot();
    const done = showGaugeFlow({ comid: '1', kind: 'river' }, true, () => el,
      { fetcher: get, now: NOW });
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    check('the chart is there while it waits', el.writes.length === 1
      && el.writes[0].includes('gc-obs"') && !el.writes[0].includes('gc-prev'),
      String(el.writes.length));
    release();
    await done;
    check('...and has the line once it comes', el.writes.length === 2
      && el.writes[1].includes('gc-prev'));
  }

  console.log('\nan older forecast that fails is left out without a word:');
  const plain = (await show({ kind: 'river' }, true,
    (kind, ts) => (ts === '20261231_14' ? null : archive(kind, ts)))).last;
  const failing = {
    'an error': () => null,
    'no connection': () => { throw new TypeError('failed to fetch'); },
    'no file': () => ({ headers: ['COMID'], values: ['1'], status: 'unavailable' }),
    'a run that is not older': () => archive('forecast', '20270101_08'),
    'only blanks': () => series(Date.UTC(2026, 11, 31, 15), 18, '', { init_hour: '20261231_14' }),
    'one value': () => series(Date.UTC(2026, 11, 31, 15), 1, 7, { init_hour: '20261231_14' }),
    'no object': () => 'busy',
    nothing: () => undefined
  };
  for (const [name, answer] of Object.entries(failing)) {
    const got = await show({ kind: 'river' }, true,
      (kind, ts) => (ts === '20261231_14' ? answer() : archive(kind, ts)));
    check(name, got.last === plain && !got.last.includes('gc-prev')
      && got.last.includes('gc-obs"'), got.last.slice(0, 40));
  }

  console.log('\nthe rest works as before:');
  const silent = await show({ kind: 'river' }, true, (kind, ts) => (kind === 'observed'
    ? { headers: ['SiteNo'], values: ['2'], status: 'unavailable' } : archive(kind, ts)));
  check('observations fall back one hour',
    silent.asked.filter((a) => a.startsWith('observed')).join()
      === 'observed 20270101_08,observed 20270101_07', silent.asked.join());
  check('without them the older forecast has nothing to be held against',
    !silent.last.includes('gc-prev') && silent.last.includes('observations unavailable'));
  const broken = await show({ kind: 'river' }, true,
    (kind, ts) => (ts === '20270101_08' && kind === 'forecast' ? null : archive(kind, ts)));
  check('a failed forecast is named beside the older one',
    broken.last.includes('forecast unavailable') && broken.last.includes('gc-prev'));
  {
    const { get } = fetcher(archive);
    await showGaugeFlow({ comid: '1', kind: 'river' }, true, () => null,
      { fetcher: get, now: NOW });
    check('a popup that was closed meanwhile is no trouble', true);
  }
  const query = [];
  await show({ comid: '7', siteNo: '11458000' }, true, (kind, ts, q) => {
    query.push(`${q.get('comid')}/${q.get('site')}`);
    return archive(kind, ts);
  });
  check('each request names the reach and the station',
    query.length === 3 && query.every((q) => q === '7/11458000'), query.join());

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall gauge-flow assertions passed');
  return failures.length ? 1 : 0;
}
