// How a server's readings become charts, and the charts' geometry.
//
// Run:  node validation_tests/js/run_servers.mjs

const BOX = { left: 40, top: 10, width: 100, height: 50 };
const HOUR = 3_600_000;

export async function runTests(s, c) {
  const failures = [];
  const check = (label, got, want) => {
    const ok = JSON.stringify(got) === JSON.stringify(want);
    console.log(`  ${ok ? 'ok  ' : 'FAIL'}  ${label}${ok ? '' : `  got ${JSON.stringify(got)}`}`);
    if (!ok) failures.push(label);
  };
  const line = (path, ...values) => ({ path: path.split('|'), mean: values, peak: values });

  console.log('names, units, and numbers:');
  check('units come from the ending',
    ['used_pct', 'rtt_ms', 'read_mb_s', 'ops_s', 'errors_total', 'mem_dirty_mb', 'queue']
      .map(s.unitOf),
    ['%', 'ms', 'MB/s', 'per s', 'per min', 'MB', '']);
  check('an unknown name is worded from itself',
    ['txg_sync_ms', 'arc_size_gb', 'tasks', '_ms'].map(s.titleOf),
    ['Txg sync', 'Arc size', 'Tasks', '_ms']);
  check('a pair gives its mean and its maximum', [s.meanOf([1, 5]), s.peakOf([1, 5])], [1, 5]);
  check('a single number is both', [s.meanOf(3), s.peakOf(3)], [3, 3]);
  check('anything else is no number',
    [null, 'x', true, [], ['a', 'b'], NaN, {}].map((v) => [s.meanOf(v), s.peakOf(v)]),
    Array(7).fill([null, null]));
  check('numbers are short and small ones are not rounded to zero',
    [0, 0.004, 0.25, 7.183, 54.31, 1234.5].map((v) => s.showValue(v)),
    ['0', '<0.01', '0.25', '7.18', '54.3', '1,235']);
  check('a missing value is a dash', [s.showValue(null, 'ms'), s.showValue(undefined)], ['—', '—']);
  check('units follow the number', [s.showValue(5, '%'), s.showValue(5, 'ms')], ['5%', '5 ms']);

  console.log('\nthe worst item of a group:');
  const disks = {
    filesystems: { '/': { used_pct: 60 }, '/a': { used_pct: [1, 97] }, '/b': {}, '/c': 5 }
  };
  check('is the one with the largest maximum', s.worstItem(disks, 'filesystems', 'used_pct'),
    { name: '/a', value: 97 });
  check('is null when nothing has the reading',
    [s.worstItem(disks, 'nfs', 'rtt_ms'), s.worstItem({ nfs: [1] }, 'nfs', 'rtt_ms')],
    [null, null]);

  console.log('\nthe list of servers:');
  const listed = (number, state, t = null) => ({ number, state, newest: t && { t } });
  check('puts problems first, then goes by number',
    s.byUrgency([listed(10, 'warn'), listed(1, 'pass'), listed(3, 'skip'), listed(2, 'warn'),
      listed(11, 'fail')]).map((x) => x.number),
    [11, 2, 10, 3, 1]);
  const now = '2026-12-31T01:00:00Z';
  check('readings are old past ten minutes, and a server without any has no age',
    ['2026-12-31T00:50:00Z', '2026-12-31T00:49:00Z', '2026-12-31T01:01:00Z', null]
      .map((t) => s.staleAge(listed(1, 'pass', t), now)),
    [null, 660_000, null, null]);

  console.log('\na chart\'s chosen point:');
  check('the last value counts only when it is recent',
    [[1, 2, null], [1, null, null], [], [0, null]].map((v) => c.lastValue(v, 2)),
    [2, null, null, 0]);
  check('keys move it and stop at the ends',
    [['ArrowLeft', null], ['ArrowLeft', 0], ['ArrowRight', 99], ['PageUp', 5], ['PageDown', 5],
      ['Home', 50], ['End', 50], ['a', 50]].map(([k, i]) => c.indexAfterKey(k, i, 100) ?? 'none'),
    [98, 0, 99, 15, 0, 0, 99, 'none']);

  console.log('\nodd names:');
  check('a name that objects inherit is worded like any other',
    ['constructor', 'toString', '__proto__'].map(s.titleOf), ['Constructor', 'ToString', 'Proto']);
  const twins = s.sections([line('g|a|b|r', 1), line('g|a · b|r', 2)])[0];
  check('two items never share a line', twins.charts[0].lines.length, 2);
  const crowd = Array.from({ length: 20_000 }, (_, i) => line(`g|item${i}|r`, i));
  const began = performance.now();
  s.sections(crowd);
  check('20,000 series take under half a second', performance.now() - began < 500, true);

  console.log('\nreadings are arranged into charts:');
  const own = s.sections([
    line('values|cpu_user_pct', 1), line('values|load1', 1), line('values|cpu_iowait_pct', 1),
    line('values|psi_io_full_pct', 1), line('values|psi_cpu_full_pct', 0),
    line('values|cores', 16), line('values|disks_seen', 40), line('values|new_thing_ms', 1)
  ]);
  check('the known ones together, the facts left out, and a new one on its own',
    own.map((x) => [x.id, x.charts.map((k) => [k.title, k.unit, k.lines.map((l) => l.name)])]),
    [['values', [
      ['Load', '', ['load']],
      ['CPU', '%', ['user', 'waiting on disk']],
      ['Time stalled', '%', ['io full']],
      ['New thing', 'ms', ['New thing']]
    ]]]);
  check('a percentage has a fixed top and the rest do not',
    own[0].charts.map((k) => k.top), [null, 100, 100, null]);

  const mixed = s.sections([
    line('zfs|tank|txg|sync_ms', 1), line('newgroup|flag_ms', 1), line('nfs|/m|rtt_ms', 1),
    line('filesystems|/|used_pct', 1), line('disks|sda|read_ms', 1)
  ]);
  check('sections have a fixed order, with unknown groups last',
    mixed.map((x) => x.id),
    ['filesystems', 'disks', 'nfs', 'newgroup', 'zfs'].map((g) => `group/${g}`));
  const [zfs] = s.sections([
    line('zfs|arc_hit_pct', 1), line('zfs|errors_total', 1), line('zfs|tank|errors_total', 2)
  ]);
  check("a group's own readings are drawn beside its items'",
    [zfs.items, zfs.hidden, zfs.charts.map((k) => k.lines.map((l) => l.name))],
    [['tank'], 0, [['Errors', 'tank'], ['Arc hit']]]);
  check('a group named like the first section is a section of its own',
    s.sections([line('values|load1', 1), line('values|gpu|temp', 1)]).map((x) => x.id),
    ['values', 'group/values']);
  check('a deeper path names its item in full', mixed[4].items, ['tank · txg']);
  check('a group without items draws one line',
    mixed[3].charts[0].lines.map((l) => l.name), ['Flag']);
  check('no readings give no sections', s.sections([]), []);

  console.log('\nan item keeps its color across a section:');
  const many = [];
  for (let i = 0; i < 8; i++) {
    many.push(line(`nfs|/m${i}|ops_s`, 10 + i), line(`nfs|/m${i}|rtt_ms`, i === 0 ? 900 : 1));
  }
  const [nfs] = s.sections(many);
  check('the busiest five are drawn in all of its charts',
    nfs.charts.map((k) => k.lines.map((l) => l.name)),
    Array(2).fill(['/m0', '/m4', '/m5', '/m6', '/m7']));
  check('...in the same colors', nfs.charts.map((k) => k.lines.map((l) => l.slot)),
    Array(2).fill([0, 1, 2, 3, 4]));
  check('...and the others are counted', nfs.hidden, 3);
  const partial = s.sections([
    line('disks|a|read_ms', 1), line('disks|b|read_ms', 1), line('disks|b|write_ms', 1)
  ])[0];
  check('an item missing from a chart does not shift the colors',
    partial.charts.map((k) => k.lines.map((l) => [l.name, l.slot])),
    [[['a', 0], ['b', 1]], [['b', 1]]]);
  const [picked] = s.sections(many, { 'group/nfs': '/m1' });
  check('a picked item is drawn alone',
    [picked.charts.map((k) => k.lines.map((l) => l.name)), picked.hidden], [[['/m1'], ['/m1']], 0]);
  check('a picked item that is gone is ignored',
    s.sections(many, { 'group/nfs': '/x' })[0].hidden, 3);

  console.log('\nthe axis:');
  check('tops are round', [0, -1, NaN, 0.03, 1, 1.01, 23, 26, 60, 100, 101].map(c.niceTop),
    [1, 1, 1, 0.05, 1, 2, 25, 50, 100, 100, 200]);
  check('the largest value skips the gaps', c.highestOf([[null, 3], [null], [2]]), 3);
  check('values stay inside the box', [-5, 0, 5, 10, 99].map((v) => c.yOf(v, 10, BOX)),
    [60, 60, 35, 10, 10]);
  check('the pointer finds its point',
    [39, 40, 64.9, 65, 140, 141].map((x) => c.indexAt(x, 4, BOX)),
    [null, 0, 0, 1, 3, null]);
  check('...and nothing in an empty chart', c.indexAt(50, 0, BOX), null);

  console.log('\nthe lines:');
  check('a gap breaks the line', c.linePath([0, 10, null, 10, 0], 10, BOX),
    'M50.0 60.0L70.0 10.0M110.0 10.0L130.0 60.0');
  check('a value alone is a short dash', c.linePath([null, 5, null, null], 10, BOX),
    'M76.0 35.0h3.0');
  check('no values draw nothing', [c.linePath([], 10, BOX), c.linePath([null], 10, BOX)], ['', '']);

  console.log('\nthe time labels:');
  const at = Date.parse('2026-12-30T01:32:00Z');
  check('a day has one every six hours, and midnight has the date',
    c.timeTicks(at, at + 24 * HOUR + 240_000, 4).map((t) => t.label),
    ['06:00', '12:00', '18:00', '12-31']);
  check('a quarter has dates', c.timeTicks(at, at + 90 * 24 * HOUR, 4).map((t) => t.label),
    ['01-02', '02-01', '03-03']);
  check('an hour has minutes', c.timeTicks(at, at + HOUR, 4).map((t) => t.label),
    ['01:45', '02:00', '02:15', '02:30']);
  check('no span has none', [c.timeTicks(at, at, 4), c.timeTicks(at, NaN, 4)], [[], []]);

  console.log(failures.length ? `\n${failures.length} FAILED` : '\nall server chart checks passed');
  return failures.length ? 1 : 0;
}
