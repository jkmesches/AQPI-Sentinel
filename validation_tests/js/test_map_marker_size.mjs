// The "Element size" setting on the map's own pins, dots, and names.
//
// Run:  node validation_tests/js/run_map_marker_size.mjs

export function runTests({ scaledSize, MarkerSizes }) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const is = (label, got, want) =>
    check(label, JSON.stringify(got) === JSON.stringify(want), JSON.stringify(got));

  console.log('a size is multiplied in place:');
  is('a number', scaledSize(12, 2), 24);
  is('a choice by feature', scaledSize(['case', ['get', 'on'], 14, 11], 2),
    ['*', 2, ['case', ['get', 'on'], 14, 11]]);
  // MapLibre refuses a zoom anywhere but at the top.
  is('a zoom ramp keeps its zooms',
    scaledSize(['interpolate', ['linear'], ['zoom'], 7, 10, 12, 14], 2),
    ['interpolate', ['linear'], ['zoom'], 7, 20, 12, 28]);
  is('a step keeps its thresholds', scaledSize(['step', ['zoom'], 3, 8, 5, 10, 7], 2),
    ['step', ['zoom'], 6, 8, 10, 10, 14]);
  is('a ramp of choices',
    scaledSize(['interpolate', ['linear'], ['zoom'], 0, ['get', 'a'], 5, 2], 2),
    ['interpolate', ['linear'], ['zoom'], 0, ['*', 2, ['get', 'a']], 5, 4]);
  is('an older style\'s stops', scaledSize({ base: 1.2, stops: [[7, 14], [11, 24]] }, 2),
    { base: 1.2, stops: [[7, 28], [11, 48]] });
  is('anything else is left alone', scaledSize('big', 2), 'big');

  const fakeMap = (layers) => {
    const writes = [];
    const get = (group) => (id, name) => layers[id][group]?.[name];
    const set = (group) => (id, name, value) => {
      writes.push(`${id} ${name}`);
      layers[id][group] ??= {};
      if (value === undefined) delete layers[id][group][name];
      else layers[id][group][name] = value;
    };
    return {
      layers, writes,
      getLayersOrder: () => Object.keys(layers), getLayer: (id) => layers[id],
      getLayoutProperty: get('layout'), setLayoutProperty: set('layout'),
      getPaintProperty: get('paint'), setPaintProperty: set('paint')
    };
  };
  const style = () => ({
    roads: { type: 'line', paint: { 'line-width': 3 } },
    dot: { type: 'circle', paint: { 'circle-radius': 4, 'circle-stroke-width': 1.5 } },
    plain: { type: 'circle' },
    city: { type: 'symbol', layout: { 'text-field': 'x', 'text-size': 12 } },
    shield: { type: 'symbol', layout: { 'text-field': 'x', 'icon-image': 'us' } }
  });

  console.log('\nthe map\'s markers and names follow the setting:');
  {
    const map = fakeMap(style());
    const before = JSON.stringify(map.layers);
    const sizes = new MarkerSizes();
    sizes.apply(map, 1);
    check('the default size touches nothing', map.writes.length === 0);
    sizes.apply(map, 2);
    const { roads, dot, plain, city, shield } = map.layers;
    check('a dot and its edge grow', dot.paint['circle-radius'] === 8
      && dot.paint['circle-stroke-width'] === 3);
    check('one without a size grows from MapLibre\'s own', plain.paint['circle-radius'] === 10);
    check('a name grows', city.layout['text-size'] === 24);
    check('...and has no icon to grow', !('icon-size' in city.layout));
    check('a road sign grows with its number', shield.layout['text-size'] === 32
      && shield.layout['icon-size'] === 2);
    check('a line does not', roads.paint['line-width'] === 3);
    map.writes.length = 0;
    sizes.apply(map, 2);
    check('a second call changes nothing', map.writes.length === 0, map.writes.join());
    sizes.apply(map, 1.5);
    check('another size starts from the first one', dot.paint['circle-radius'] === 6
      && city.layout['text-size'] === 18);
    map.layers.dot = style().dot;
    map.layers.fresh = style().city;
    sizes.apply(map, 1.5);
    check('a layer that was added again is sized once',
      map.layers.dot.paint['circle-radius'] === 6);
    check('...and so is a new one', map.layers.fresh.layout['text-size'] === 18);
    delete map.layers.fresh;
    sizes.apply(map, 1);
    for (const layer of Object.values(map.layers)) {
      if (layer.paint && Object.keys(layer.paint).length === 0) delete layer.paint;
    }
    check('back at the default, all is as it was', JSON.stringify(map.layers) === before,
      JSON.stringify(map.layers));
  }

  console.log('\na new style starts over:');
  {
    const map = fakeMap(style());
    const sizes = new MarkerSizes();
    sizes.apply(map, 2);
    // The next style's own size happens to equal the one on screen.
    map.layers.city.layout['text-size'] = 24;
    sizes.forget();
    sizes.apply(map, 2);
    check('its sizes are its own', map.layers.city.layout['text-size'] === 48);
  }

  console.log(failures.length ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall marker-size assertions passed');
  return failures.length ? 1 : 0;
}
