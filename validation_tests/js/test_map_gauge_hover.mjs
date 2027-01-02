// The name beside a stream gauge or a camera while the pointer is over it.
//
// Run:  node validation_tests/js/run_map_gauge_hover.mjs

export function runTests(mod) {
  const { canHover, gaugeKey, NameLabel } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  /** A label whose popups only note that they came and went. */
  const label = () => {
    const log = [];
    const names = new NameLabel((name, at) => {
      log.push(`+${name}@${at.join()}`);
      return { remove: () => log.push(`-${name}`) };
    });
    return { names, log };
  };
  const napa = { comid: '1', siteNo: '11', name: 'Napa River' };
  const conn = { comid: '1', siteNo: '12', name: 'Conn Creek' };

  console.log('one name at a time:');
  {
    const { names, log } = label();
    names.showGauge(napa, [1, 2]);
    for (let i = 0; i < 50; i++) names.showGauge({ ...napa }, [1, 2]);
    check('moving within a dot opens it once', log.join() === '+Napa River@1,2', log.join());
    names.showGauge(conn, [3, 4]);
    check('a touching dot on the same reach takes over',
      log.join() === '+Napa River@1,2,-Napa River,+Conn Creek@3,4', log.join());
    names.clear();
    names.clear();
    check('leaving removes it once', log.at(-1) === '-Conn Creek' && log.length === 4);
    names.showGauge(conn, [3, 4]);
    check('it comes back', log.at(-1) === '+Conn Creek@3,4');
    names.show('camera 12', 'Conn Creek bridge', [3, 4]);
    check('a camera at the gauge takes over from it',
      log.slice(-2).join() === '-Conn Creek,+Conn Creek bridge@3,4', log.join());
  }

  console.log('\na gauge without a name, and a page without a map:');
  {
    const { names, log } = label();
    names.showGauge({ comid: '948020', name: '' }, [0, 0]);
    check('the COMID stands in', log.join() === '+COMID 948020@0,0', log.join());
    const none = new NameLabel(() => null);
    none.showGauge(napa, [1, 2]);
    none.clear();
    check('no map is no trouble', true);
    check('a gauge is known by its station, else by its reach',
      gaugeKey(napa) === '11' && gaugeKey({ comid: '5' }) === '5'
      && gaugeKey({ comid: '5', siteNo: '' }) === '5');
  }

  console.log('\na touch screen gets no name:');
  {
    const asked = [];
    const screen = (matches) => (query) => { asked.push(query); return { matches }; };
    check('a mouse can rest on a dot', canHover(screen(true)) === true);
    check('a finger cannot', canHover(screen(false)) === false);
    check('the browser is asked about hovering', asked.every((q) => q === '(hover: hover)'));
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall gauge-hover assertions passed');
  return failures.length ? 1 : 0;
}
