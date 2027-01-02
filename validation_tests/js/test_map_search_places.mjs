// What the search box can find, and the popups it opens.
//
// Run:  node validation_tests/js/run_map_search_places.mjs
//
// The searches run on the files the map serves, so a rebuilt file that loses a
// field or a well-known place fails here.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const SITES = [
  { comid: '8272725', lat: 38.5, lon: -122.9, status: 'B', kind: 'river', site_no: '11467000',
    name: 'Russian River at Hacienda Bridge near Guerneville' },
  { comid: '948020', lat: 37.5, lon: -122.3, status: 'R' }
];
const ALL = ['watersheds', 'rivers', 'reservoirs', 'stream_gauges', 'burn_scars', 'cameras'];
const LAKE_KINDS = ['lake', 'pond', 'reservoir', 'lagoon', 'bay'];

export async function runTests({ places, dams, search, scars, data }) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const asked = [];
  const serve = (broken = []) => async (url) => {
    asked.push(url);
    if (broken.includes(url)) return { ok: false, status: 503, json: async () => ({}) };
    if (url.startsWith('/api/')) return { ok: true, json: async () => ({ sites: SITES }) };
    const body = readFileSync(join(data, url.replace('/data/', '')), 'utf8');
    return { ok: true, json: async () => JSON.parse(body) };
  };
  const quiet = async (work) => {
    const warn = console.warn;
    console.warn = () => {};
    try { return await work(); } finally { console.warn = warn; }
  };

  console.log('the map\'s own files answer the searches people make:');
  const all = await places.loadPlaces(ALL, 'aqpi', serve());
  const index = search.buildIndex(all.places);
  {
    const first = (q) => search.searchEntries(index, q)[0]?.entry;
    const expect = [
      ['russian river', 'river', 'Russian River'], ['lake berryessa', 'lake', 'Lake Berryessa'],
      ['monticello dam', 'dam', 'Monticello Dam'],
      ['shasta dam', 'dam', 'Shasta'], ['trinity dam', 'dam', 'Trinity'],
      ['oroville', 'dam', 'Oroville'], ['11467000', 'gauge', 'Hacienda'],
      ['8272725', 'gauge', 'Hacienda'], ['hacienda bridge', 'gauge', 'Hacienda'],
      ['18020162', 'watershed', 'Upper Putah'], ['upper putah', 'watershed', 'Upper Putah'],
      ['pickett fire', 'burn scar', 'Pickett Fire'], ['948020', 'gauge', 'COMID 948020'],
      ['dumbarton', 'camera', 'Dumbarton Bridge'], ['tv139', 'camera', 'Atherton'],
      ['guadalupe webcam', 'camera', 'Guadalupe River']
    ];
    for (const [query, kind, name] of expect) {
      const hit = first(query);
      check(`"${query}" finds a ${kind}`, hit?.kind === kind && hit.name.includes(name),
        `${hit?.kind}: ${hit?.name}`);
    }
    const camerasFor = (q) => search.searchEntries(index, q, Infinity)
      .map((h) => h.entry).filter((e) => e.kind === 'camera').map((e) => e.name);
    const shown = all.places.filter((p) => p.kind === 'camera').length;
    check('there are cameras to find', shown > 30, String(shown));
    for (const query of ['camera', 'cameras', 'webcam', 'live feed', 'cctv', 'traffic camera']) {
      check(`"${query}" lists all the cameras`, camerasFor(query).length === shown,
        String(camerasFor(query).length));
    }
    const withVideo = all.places.filter((p) => p.kind === 'camera'
      && p.props.views.some((v) => v.video)).map((p) => p.name).sort();
    for (const query of ['video', 'live video', 'camera video']) {
      check(`"${query}" lists the cameras with live video only`, withVideo.length > 0
        && camerasFor(query).sort().join() === withVideo.join(), camerasFor(query).join('; '));
    }
    for (const [query, name] of [['caltrans', 'Lucky Drive'], ['hwy 37', 'Atherton'],
      ['sr37', 'SR 121'], ['highway 101', 'Manzanita'], ['i880', 'Coyote Creek'],
      ['state route 37', 'Atherton'], ['ca 84', 'Dumbarton'], ['interstate 580', 'San Rafael'],
      ['novato', 'Atherton'], ['mill valley', 'Manzanita'], ['san jose camera', 'Guadalupe'],
      ['livermore', 'Altamont'], ['delta camera', 'Rio Vista']]) {
      check(`"${query}" finds the camera at ${name}`,
        camerasFor(query).some((n) => n.includes(name)), camerasFor(query).join('; '));
    }
    for (const [query, what] of [['us 12', 'a road of another kind'],
      ['interstate 37', 'a state route as an interstate'], ['live oak', 'a town called Oakley']]) {
      check(`"${query}" doesn't find ${what}`, camerasFor(query).length === 0,
        camerasFor(query).join('; '));
    }
    check('a creek by the town\'s name is before a camera in the town',
      first('novato').name === 'Novato Creek', first('novato').name);
    check('nothing is missing', all.missing.length === 0, all.missing.join());
    check('each entry can be flown to', index.length === all.places.length,
      `${index.length} of ${all.places.length}`);
    const overlayOf = { river: 'rivers', dam: 'reservoirs', gauge: 'streamGauges',
      watershed: 'watersheds', 'burn scar': 'burnScars', camera: 'cameras' };
    // The basemap draws the lakes, so choosing one turns nothing on.
    check('each entry names the overlay that draws it, and a lake none',
      index.every((e) => e.overlay === overlayOf[e.kind]
        && (e.overlay === undefined) === LAKE_KINDS.includes(e.kind)));
    // Without these a picked result opens an empty popup.
    check('a dam, a gauge, a camera, and a burn scar carry what their popup shows',
      first('shasta dam').props?.storage_af > 0 && first('11467000').props?.comid === '8272725'
      && first('tv139').props?.views?.[0].url.endsWith('.jpg')
      && first('pickett fire').props?.ALARM_DATE > 0);
    check('a river, a watershed, and a burn scar have an area to fit',
      ['russian river', 'upper putah', 'pickett fire'].every((q) => first(q).bounds?.length === 4));
    const dry = search.searchEntries(index, 'dry creek', 500)
      .filter((h) => h.entry.kind === 'river');
    const rows = dry.map((h) => `${h.entry.name}: ${h.entry.detail}`);
    check('creeks with one name can be told apart', dry.length > 20
      && rows.length - new Set(rows).size <= 2, `${new Set(rows).size} of ${rows.length}`);
    check('...by the river they flow into', rows.some((r) => r.includes(': into ')), rows[0]);
    const into = (q) => search.searchEntries(index, q).map((h) => h.entry.detail);
    check('...which a search can name', into('mill creek tule')[0]?.includes('into Tule River'),
      into('mill creek tule')[0]);
    check('the American River is there', first('american river')?.name === 'American River');
  }

  console.log('\nlakes, ponds, and the like are found:');
  {
    const hits = (q) => search.searchEntries(index, q, 500).map((h) => h.entry);
    const expect = [
      ['tahoe', 'lake', 'Lake Tahoe'], ['clear lake', 'lake', 'Clear Lake'],
      ['lake merced', 'lake', 'Lake Merced'], ['merritt', 'lake', 'Lake Merritt'],
      ['berryessa lake', 'lake', 'Lake Berryessa'], ['oroville lake', 'lake', 'Lake Oroville'],
      ['springs crystal low', 'reservoir', 'Lower Crystal Springs Reservoir'],
      ['haypress pond', 'pond', 'Haypress Pond'], ['pond hayp', 'pond', 'Haypress Pond'],
      ['lexington', 'reservoir', 'Lexington Reservoir'],
      ['bolinas lagoon', 'lagoon', 'Bolinas Lagoon'], ['tomales bay', 'bay', 'Tomales Bay'],
      ['blue heron', 'lake', 'Blue Heron Lake'], ['stow lake', 'lake', 'Blue Heron Lake'],
      ['stow', 'lake', 'Blue Heron Lake'], ['trinity lake', 'lake', 'Trinity Lake']
    ];
    for (const [query, kind, name] of expect) {
      const [hit] = hits(query);
      check(`"${query}" finds ${name}`, hit?.kind === kind && hit.name === name,
        `${hit?.kind}: ${hit?.name}`);
    }
    const [clear] = hits('clear lake');
    check('the largest of one name is first, with its area and watershed',
      clear.detail === 'Upper Cache watershed, 39,700 acres', clear.detail);
    check('an outline gives an area to fit', clear.bounds?.length === 4);
    const [bolinas] = hits('bolinas lagoon');
    check('without one there is a zoom', !bolinas.bounds && bolinas.zoom === 13);
    check('a bay is seen from farther out', hits('tomales bay')[0].zoom === 11);
    const [stow] = hits('stow lake');
    check('a former name is explained', stow.detail.startsWith('formerly Stow Lake, '),
      stow.detail);
    const mud = hits('mud lake').filter((e) => e.name === 'Mud Lake');
    check('the Mud Lakes can be told apart', mud.length > 20
      && new Set(mud.map((e) => e.detail)).size === mud.length, `${mud.length}`);
    const popup = places.placePopupHtml(clear);
    check('the popup has the name and the line below it',
      popup.includes('Clear Lake') && popup.includes('39,700 acres'), popup);
  }

  console.log('\na lake and its dam are two different rows:');
  {
    const rows = (q) => search.searchEntries(index, q).slice(0, 2)
      .map((h) => `${h.entry.kind}: ${h.entry.name}`).join(', ');
    check('the lake is before the dam that has its name as another',
      rows('folsom lake') === 'lake: Folsom Lake, dam: Folsom Dam', rows('folsom lake'));
    // The inventory has "Clair Engle Lake, Trinity Lake" in one field.
    check('...also if it has several, in any order',
      rows('lake trinity').startsWith('lake: Trinity Lake,')
      && rows('trinity lake') === 'lake: Trinity Lake, dam: Trinity Dam',
      `${rows('lake trinity')} / ${rows('trinity lake')}`);
    check('a dam with the lake\'s name alone is called a dam',
      rows('donner lake') === 'lake: Donner Lake, dam: Donner Lake Dam', rows('donner lake'));
    const point = { type: 'Point', coordinates: [-122, 38] };
    const names = (...list) => places.damPlaces({ type: 'FeatureCollection',
      features: list.map((name) => ({ type: 'Feature', geometry: point, properties: { name } })) })
      .map((e) => e.name).join();
    const plain = ['Folsom Dam', 'Shaver Lake Dam', 'Gasburg Creek Dike', 'Empire Weir No. 2'];
    check('one that says what it is keeps its name', names(...plain) === plain.join(),
      names(...plain));
    check('...and the others get Dam', names('Briones', 'Salt Springs')
      === 'Briones Dam,Salt Springs Dam', names('Briones', 'Salt Springs'));
    check('...and the popup keeps the inventory\'s', places.damPlaces({ type: 'FeatureCollection',
      features: [{ type: 'Feature', geometry: point, properties: { name: 'Red Lake' } }] })[0]
      .props.name === 'Red Lake');
    const waters = new Set(index.filter((e) => LAKE_KINDS.includes(e.kind)).map((e) => e.name));
    const twins = index.filter((e) => e.kind === 'dam' && waters.has(e.name));
    check('no dam reads like a lake', waters.size > 1000 && twins.length === 0,
      twins.map((e) => e.name).join());
  }

  console.log('\na lake list with odd entries:');
  {
    const lake = (properties, geometry = { type: 'Point', coordinates: [-122, 38] }) => (
      { type: 'Feature', geometry, properties });
    const read = (...features) => places.lakePlaces({ type: 'FeatureCollection', features });
    const sized = (acres) => read(lake({ name: 'A', kind: 'pond', acres }))[0].detail;
    check('ponds keep a decimal', sized(5.54) === '5.5 acres' && sized(1) === '1 acre'
      && sized(0.02) === 'under 0.1 acres' && sized(0.1) === '0.1 acres'
      && sized(9.9) === '9.9 acres' && sized(10.4) === '10 acres',
      [5.54, 1, 0.02, 0.1, 9.9, 10.4].map(sized).join());
    check('an entry without a name, a place, or a known kind is left out', read(
      lake({ kind: 'lake' }), lake({ name: 'B', kind: 'lake' }, null),
      lake({ name: 'C', kind: 'radar' }), lake({ name: 'D' }), lake(null)).length === 0);
    const [bare] = read(lake({ name: 'E', kind: 'lake', basin: '' }));
    check('without a watershed or an area there is no second line', bare.detail === undefined);
    check('...and the popup says what it is', places.placePopupHtml(bare).includes('>lake<'));
  }

  console.log('\na fire the slider can\'t reach is not offered:');
  {
    const now = Date.UTC(2027, 0, 1);
    const ring = [[-122, 38], [-121, 38], [-121, 39], [-122, 38]];
    const fire = (name, yearsAgo, extra = {}) => ({ type: 'Feature',
      geometry: { type: 'Polygon', coordinates: [ring] },
      properties: { FIRE_NAME: name, YEAR_: 2024, ALARM_DATE: now - yearsAgo * scars.YEAR_MS,
        ...extra } });
    const found = places.firePlaces({ type: 'FeatureCollection', features: [
      fire('NEW', 0.01, { GIS_ACRES: 6822.29 }), fire('EDGE', 4.99, { GIS_ACRES: 5.24 }),
      fire('OLD', 5.01),
      fire('UNDATED', 1, { ALARM_DATE: null })] }, now);
    const names = found.map((e) => e.name).join();
    check('only the ones within five years', names === 'New Fire,Edge Fire', names);
    check('the size tells two fires of one year apart', found[0].detail === '2024, 6,822 acres',
      found[0].detail);
    check('a small one keeps a decimal', found[1].detail === '2024, 5.2 acres', found[1].detail);
  }

  console.log('\nthe box fetches once, and then only what failed:');
  {
    const lists = new places.PlaceLists();
    let now = 1000;
    const clock = () => now;
    const load = (broken) => quiet(() => lists.load(ALL, 'aqpi', serve(broken), clock));
    asked.length = 0;
    await Promise.all([load(['/data/dams-norcal.json']), load([]), load([])]);
    check('keystrokes during the load fetch nothing', asked.length === 7, String(asked.length));
    check('the failed list is named', lists.missing.join() === 'dams', lists.missing.join());
    const before = lists.places.length;
    asked.length = 0;
    now += places.RETRY_MS - 1;
    check('it is not asked for again at once', !lists.due(now));
    await load([]);
    check('...whatever is typed', asked.length === 0, asked.join());
    now += 1;
    await load([]);
    check('later it is, and it alone', asked.join() === '/data/dams-norcal.json', asked.join());
    check('its entries join the others', lists.missing.length === 0 && lists.places.length > before
      && new Set(lists.places.map((p) => p.kind + p.id)).size === lists.places.length);
    check('a full set is never read again', !lists.due(Number.MAX_SAFE_INTEGER));
  }

  console.log('\na profile searches only what it has:');
  {
    asked.length = 0;
    const xqpi = await places.loadPlaces(['burn_scars'], 'xqpi', serve());
    check('only its burn scars are fetched', asked.join() === '/data/burn-scars-xqpi.json',
      asked.join());
    check('...and found', xqpi.places.length > 0
      && xqpi.places.every((p) => p.kind === 'burn scar'));
    asked.length = 0;
    await places.loadPlaces(['rivers'], 'aqpi', serve());
    check('the lakes come with the rivers',
      asked.sort().join() === '/data/lakes-norcal.json,/data/river-names-norcal.json',
      asked.join());
  }

  console.log('\na list that fails costs only itself:');
  {
    const part = await quiet(() => places.loadPlaces(
      ALL, 'aqpi', serve(['/data/dams-norcal.json', '/api/upstream/stream_gauges'])));
    check('the missing lists are named', part.missing.sort().join() === 'dams,gauges',
      part.missing.join());
    check('the others are there', part.places.some((p) => p.kind === 'river')
      && !part.places.some((p) => p.kind === 'dam'));
    const bad = await quiet(() => places.loadPlaces(['stream_gauges'], 'aqpi',
      async () => ({ ok: true, json: async () => ({}) })));
    check('a reply of the wrong shape counts as missing', bad.missing.join() === 'gauges');
  }

  console.log('\nlists and popups read well:');
  {
    check('one', places.listOf(['dams']) === 'dams');
    check('two', places.listOf(['dams', 'rivers']) === 'dams and rivers');
    check('three', places.listOf(['a', 'b', 'c']) === 'a, b, and c');
    const html = places.placePopupHtml({ name: '<b>Creek', kind: 'river', detail: 'A & B' });
    check('a name is escaped', html.includes('&lt;b&gt;Creek') && !html.includes('<b>'), html);
    check('...and so is the line below it', html.includes('A &amp; B'), html);
  }

  console.log('\na dam\'s popup shows what the inventory has:');
  {
    const shasta = dams.damPopupHtml({ name: 'Shasta Dam', also: 'Shasta Lake',
      river: 'Sacramento River', storage_af: 4661860, height_ft: 602, year: 1945,
      purpose: 'Irrigation' });
    for (const text of ['Shasta Dam', 'Shasta Lake', 'Sacramento River',
      '4,661,860 acre-ft (5.75 km³)', '602 ft (183 m)', 'irrigation', '1945']) {
      check(`shows ${text}`, shasta.includes(text));
    }
    check('a small pond keeps its digits',
      dams.storageText(52) === '52 acre-ft (0.064 million m³)', dams.storageText(52));
    check('a middling one is in millions',
      dams.storageText(50000) === '50,000 acre-ft (62 million m³)', dams.storageText(50000));
    check('an empty reservoir is zero, not unknown', dams.storageText(0).startsWith('0 acre-ft'));
    const bare = dams.damPopupHtml({ name: 'X<i>', storage_af: null });
    check('unknown values have no row', !/storage|height|built|river|purpose/.test(bare), bare);
    check('a name is escaped', bare.includes('X&lt;i&gt;'));
    const hostile = dams.damPopupHtml({ name: 'X', also: '<img>', river: '<a>', purpose: '<u>' });
    check('...and the rows are', !/<img|<a>|<u>/.test(hostile), hostile);
    const odd = dams.damPopupHtml({ name: 7, also: 5, river: 3, purpose: 9, year: 0 });
    check('a number in place of a name still opens', /5.*3.*9/.test(odd) && !odd.includes('built'));
    check('a large one is in km³', dams.storageText(90000) === '90,000 acre-ft (0.111 km³)',
      dams.storageText(90000));
  }

  console.log('\na searched burn scar fits in the slider\'s window:');
  {
    const now = Date.UTC(2027, 0, 1);
    const ago = (years) => now - years * scars.YEAR_MS;
    check('two and a half years need three', scars.burnScarWindow(ago(2.5), now) === 3);
    check('a fire without a date asks for none', scars.burnScarWindow(NaN, now) === 0);
  }

  console.log(failures.length ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall search-place assertions passed');
  return failures.length ? 1 : 0;
}
