// The light basemap's recoloring.
//
// Run:  node validation_tests/js/run_map_basemap.mjs

export function runTests({ basemapUrl, swapBasemap, tuneBasemap }) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  // Ids from Stadia's outdoors style on 2027-01-01.
  const line = (id) => ({ id, type: 'line' });
  const layers = [{ id: 'background', type: 'background' }, { id: 'water', type: 'fill' },
    line('waterway-river'), line('highway-motorway'), line('highway-motorway-casing'),
    line('bridge-motorway'), line('tunnel-minor'), line('highway-path'),
    line('bridge-railway'), line('railway'), line('boundary-land-level-2'),
    { id: 'highway-area', type: 'fill' }, { id: 'highway-name-major', type: 'symbol' },
    { id: 'park-reserve', type: 'symbol' }, { id: 'poi-level-2', type: 'symbol' },
    { id: 'place-city', type: 'symbol' }, { id: 'park', type: 'fill' }];
  const painted = (theme, list) => {
    const out = new Map();
    tuneBasemap({
      getLayer: (id) => list?.find((l) => l.id === id),
      getStyle: () => (list ? { layers: list } : undefined),
      setPaintProperty: (id, name, value) => {
        if (!list?.some((l) => l.id === id)) throw new Error(`no layer ${id}`);
        out.set(id, [name, value]);
      },
      setLayoutProperty: (id, name, value) => out.set(id, [name, value])
    }, theme);
    return out;
  };

  console.log('each theme has its basemap:');
  check('light is outdoors', basemapUrl('light').endsWith('/styles/outdoors.json'));
  check('dark is unchanged', basemapUrl('dark').endsWith('/styles/alidade_smooth_dark.json'));

  console.log('\nthe light one is recolored:');
  const light = painted('light', layers);
  check('the land is', light.get('background')?.[0] === 'background-color');
  check('the water is', light.get('water')?.[0] === 'fill-color'
    && light.get('waterway-river')?.[1] === light.get('water')[1]);
  check('roads, bridges, and tunnels have one color',
    new Set(['highway-motorway', 'bridge-motorway', 'tunnel-minor']
      .map((id) => light.get(id)?.[1])).size === 1 && light.has('tunnel-minor'));
  check('their edges have another',
    light.get('highway-motorway-casing')?.[1] !== light.get('highway-motorway')?.[1]);
  const kept = ['highway-path', 'bridge-railway', 'railway', 'boundary-land-level-2',
    'highway-area', 'highway-name-major', 'place-city', 'park'];
  check('park and shop names are hidden', ['park-reserve', 'poi-level-2']
    .every((id) => light.get(id)?.join() === 'visibility,none'));
  check('the rest keeps its own', kept.every((id) => !light.has(id)),
    kept.filter((id) => light.has(id)).join());

  console.log('\nnothing else is touched:');
  check('the dark one is left alone', painted('dark', layers).size === 0);
  check('a layer that is gone is skipped', painted('light', [line('highway-minor')]).size === 1);
  check('a style that is not there yet is too', painted('light', undefined).size === 0);

  console.log('\na theme switch waits for the new style:');
  {
    const log = [];
    const waiting = [];
    let loading = false;
    const map = {
      getTerrain: () => (loading ? null : { source: 'terrain-dem' }),
      setTerrain: (t) => {
        if (loading) throw new Error('Style is not done loading.');
        log.push(`terrain ${t}`);
      },
      setStyle: (url, options) => log.push(`style ${url.split('/').pop()} ${options.diff}`),
      once: (event, run) => waiting.push([event, run])
    };
    const fire = (event) => waiting.splice(0).forEach(([name, run]) => {
      if (name === event) run();
      else waiting.push([name, run]);
    });
    let theme = 'light';
    const ready = [];
    const swap = (to) => {
      theme = to;
      swapBasemap(map, to, (t) => t === theme, () => ready.push(to));
    };
    swap('light');
    check('the mesh goes before the style, which is replaced whole',
      log.join() === 'terrain null,style outdoors.json false', log.join());
    // The bug: the old style fires this while the new one is being fetched.
    fire('styledata');
    check('an event of the old style changes nothing', ready.length === 0);
    fire('style.load');
    check('the layers go back once the new one is loaded', ready.join() === 'light');
    ready.length = 0;
    swap('dark');
    loading = true;
    swap('light');
    fire('style.load');
    check('a second switch during the fetch wins', ready.join() === 'light', ready.join());
  }

  console.log(failures.length ?`\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall basemap assertions passed');
  return failures.length ? 1 : 0;
}
