// The cameras on the map: the list, the popup, its pictures, and the marker.
//
// Run:  node validation_tests/js/run_map_cameras.mjs

const T0 = Date.parse('2027-01-02T12:00:00Z');
const SITE = {
  name: 'Dumbarton Bridge', owner: 'Caltrans',
  views: [{ id: 'TV950', name: '', url: 'https://cwwp2.dot.ca.gov/a.jpg' }]
};
const PAIR = {
  name: 'Altamont Creek', owner: 'USGS',
  views: [{ id: 'up', name: 'upstream', url: 'https://x.test/up.jpg' },
    { id: 'down', name: 'downstream', url: 'https://x.test/down.jpg' }]
};

/** Let the promises that are ready run. */
const settle = () => new Promise((done) => setTimeout(done, 0));

/** An image of one color, with a share of its rows in another. */
function pixels(rows, color, other = color, share = 0) {
  const width = 64;
  const out = [];
  for (let i = 0; i < width * rows; i++) {
    out.push(...(i < width * rows * share ? other : color), 255);
  }
  return out;
}
const WHITE = [255, 255, 255];
const NAVY = [0, 0, 110];
const CARD = pixels(48, WHITE, NAVY, 0.06);
const PICTURE = pixels(48, [90, 100, 110]);

/** A popup with one box per view, as the page would have after `cameraPopupHtml`. */
function popupFor(site) {
  const boxes = site.views.map(() => {
    const parts = {
      a: { hidden: false }, img: { hidden: true, src: '' },
      '[data-camera-status]': { textContent: 'loading…' }
    };
    return { parts, querySelector: (q) => parts[q] ?? null };
  });
  return {
    boxes, querySelectorAll: () => boxes,
    img: (i = 0) => boxes[i].parts.img, link: (i = 0) => boxes[i].parts.a,
    status: (i = 0) => boxes[i].parts['[data-camera-status]'].textContent
  };
}

/** A camera's server, whose answers the test sets, and the feed's options. */
function bench() {
  const state = { asked: [], reply: {}, now: T0, pixels: PICTURE, read: 0, tick: null, ended: 0 };
  const fetcher = (url, init) => {
    state.asked.push({ url, init });
    const { stamp = 'Sat, 02 Jan 2027 11:58:00 GMT', status = 200, error, wait } = state.reply;
    if (error) return Promise.reject(error);
    const reply = {
      ok: status === 200, status, body: { cancel: async () => {} },
      headers: { get: () => stamp }, blob: async () => ({ of: url })
    };
    return wait ? wait.then(() => reply) : Promise.resolve(reply);
  };
  return {
    state,
    options: {
      fetcher, now: () => state.now,
      readPixels: async () => { state.read += 1; return state.pixels; },
      repeat: (tick, everyMs) => {
        state.tick = tick;
        state.every = everyMs;
        return () => { state.ended += 1; };
      }
    }
  };
}

function testList(check, { cameras, list }) {
  console.log('the list that ships:');
  const sites = list.features.map((f) => cameras.cameraSite(f.properties));
  const views = sites.flatMap((s) => s.views);
  check('each place has a name, an owner, and a picture',
    sites.every((s) => s.name && ['Caltrans', 'USGS'].includes(s.owner) && s.views.length > 0));
  check('no camera and no place is there twice',
    new Set(views.map((v) => v.id)).size === views.length
    && new Set(sites.map((s) => s.name)).size === sites.length);
  check('views at one place can be told apart', sites.every((s) =>
    s.views.length === 1 || (s.views.every((v) => v.name)
      && new Set(s.views.map((v) => v.name)).size === s.views.length)));
  check('the pictures come only from the two owners', views.every((v) =>
    ['cwwp2.dot.ca.gov', 'usgs-nims-images.s3.amazonaws.com'].includes(new URL(v.url).host)));
  check('each place is in the region', list.features.every((f) => {
    const [lng, lat] = f.geometry.coordinates;
    return lng > -123.6 && lng < -121.2 && lat > 36.8 && lat < 38.9;
  }));
  for (const id of ['TV950', 'TV139', 'TV136', 'CA_GUADALUPE_R_ABV_HWY_101_A_SAN_JOSE_CA']) {
    check(`${id} is on it`, views.some((v) => v.id === id));
  }
}

function testPopup(check, { cameras }) {
  const { cameraSite, cameraPopupHtml } = cameras;
  console.log('\nthe popup:');
  const clicked = { ...PAIR, views: JSON.stringify(PAIR.views) };
  check('a clicked marker reads the same as a search result',
    JSON.stringify(cameraSite(clicked)) === JSON.stringify(cameraSite(PAIR)));
  for (const [what, props] of [['no properties', null], ['broken JSON', { views: '[{' }],
    ['a number', { views: 4 }], ['an entry of nothing', { views: [null, {}] }],
    ['a script address', { views: [{ id: 'x', name: '', url: 'javascript:alert(1)' }] }]]) {
    check(`${what} gives a place without pictures`, cameraSite(props).views.length === 0);
  }
  const html = cameraPopupHtml(PAIR);
  check('a box per view', html.match(/data-camera="/g).length === 2);
  check('each view is named', html.includes('<span>upstream</span>')
    && html.includes('alt="Altamont Creek, downstream"'));
  check('one view needs no name', !cameraPopupHtml(SITE).includes('<span></span>'));
  check('a link tells its target nothing', html.match(/rel="noopener noreferrer"/g).length === 2);
  check('a place without pictures says so',
    cameraPopupHtml({ ...SITE, views: [] }).includes('no picture'));
  const evil = cameraPopupHtml({ name: '<img src=x>', owner: '"&', views: [
    { id: '"><b>', name: '<i>', url: 'https://x.test/"onerror="1' }] });
  check('names are text and never markup',
    !/<img src=x>|<b>|<i>|"onerror/.test(evil), evil);
}

function testTime(check, { cameras }) {
  const { pictureTime } = cameras;
  console.log('\nhow old a picture is:');
  const MIN = 60_000;
  for (const [age, text] of [
    [0, '12:00Z · 0 s ago'], [59_999, '11:59Z · 59 s ago'], [MIN, '11:59Z · 1 min ago'],
    [60 * MIN - 1, '11:00Z · 59 min ago'], [60 * MIN, '11:00Z · 1 h ago'],
    [24 * 60 * MIN - 1, '12:00Z · 23 h ago'], [24 * 60 * MIN, '2027-01-01 · 1 day ago'],
    [72 * 60 * MIN, '2026-12-30 · 3 days ago'], [-5 * MIN, '12:05Z · 0 s ago']
  ]) {
    const got = pictureTime(T0 - age, T0);
    check(`${age / 1000} s old`, got === text, got);
  }
}

function testCard(check, { cameras }) {
  const { isUnavailableCard } = cameras;
  console.log('\na card is not a picture:');
  check('the card', isUnavailableCard(CARD, 64));
  check('a picture', !isUnavailableCard(PICTURE, 64));
  check('a washed-out picture has no navy', !isUnavailableCard(pixels(48, WHITE), 64));
  check('a half-white picture from a faulty camera',
    !isUnavailableCard(pixels(48, WHITE, NAVY, 0.45), 64));
  const withBar = pixels(48, WHITE, NAVY, 0.06);
  for (let i = 4 * 64 * 43; i < withBar.length; i++) withBar[i] = 90;
  check('the gray bar along the bottom doesn\'t count', isUnavailableCard(withBar, 64));
  check('nothing is not a card', !isUnavailableCard([], 64));
}

function testPan(check, { cameras }) {
  const { panToFit } = cameras;
  console.log('\nmoving the map to fit the popup:');
  const room = { left: 300, right: 1300, top: 150, bottom: 750 };
  const box = (left, top, width = 400, height = 400) =>
    ({ left, top, right: left + width, bottom: top + height });
  for (const [what, popup, move] of [
    ['one that fits stays', box(500, 200), [0, 0]],
    ['below the edge', box(500, 400), [0, 58]], ['above it', box(500, 100), [0, -58]],
    ['past the right', box(1000, 200), [108, 0]], ['past the left', box(290, 200), [-18, 0]],
    ['one too tall keeps its top', box(500, 200, 400, 900), [0, 42]]
  ]) {
    const got = panToFit(popup, room, 8);
    check(what, got[0] + 0 === move[0] && got[1] + 0 === move[1], got.join());
  }
}

async function testFeed(check, { feed }) {
  const made = [];
  const freed = [];
  const real = { make: URL.createObjectURL, free: URL.revokeObjectURL, warn: console.warn };
  URL.createObjectURL = () => { made.push(`blob:${made.length}`); return made.at(-1); };
  URL.revokeObjectURL = (url) => freed.push(url);
  console.warn = () => {};
  const watch = async (site, set = {}) => {
    const { state, options } = bench();
    Object.assign(state, set);
    const popup = popupFor(site);
    const stop = feed.watchCameras(popup, site, options);
    await settle();
    return { state, popup, stop, again: async () => { state.tick(); await settle(); } };
  };
  try {
    console.log('\npictures in an open popup:');
    {
      const { state, popup, stop, again } = await watch(SITE);
      const { init, url } = state.asked[0];
      check('the picture shows at once', popup.img().src === 'blob:0' && !popup.img().hidden);
      check('...with its time', popup.status() === '11:58Z · 2 min ago', popup.status());
      check('the browser checks for a newer one and sends no referrer or cookie',
        url === SITE.views[0].url && init.cache === 'no-cache' && init.credentials === 'omit'
        && init.referrerPolicy === 'no-referrer');
      check('it asks again every 30 s', state.every === 30_000);
      state.now += 60_000;
      await again();
      check('the same picture is kept, and its age goes on',
        made.length === 1 && state.read === 1 && popup.status() === '11:58Z · 3 min ago');
      state.reply = { stamp: 'Sat, 02 Jan 2027 12:01:00 GMT' };
      await again();
      check('a new one takes its place', popup.img().src === 'blob:1'
        && popup.status() === '12:01Z · 0 s ago', popup.status());
      check('...and the old one is let go', freed.join() === 'blob:0');
      stop();
      check('closing lets go of the last one and ends the timer',
        freed.join() === 'blob:0,blob:1' && state.ended === 1);
    }

    console.log('\na camera that is down:');
    {
      const { state, popup, again } = await watch(SITE, { pixels: CARD });
      check('the card is never shown', popup.img().hidden && popup.img().src === '');
      check('...and leaves no empty box', popup.link().hidden === true);
      check('...and the popup says so', popup.status() === 'camera unavailable', popup.status());
      state.pixels = PICTURE;
      state.reply = { stamp: 'Sat, 02 Jan 2027 11:59:00 GMT' };
      await again();
      check('it comes back by itself', !popup.img().hidden && !popup.link().hidden
        && popup.status() === '11:59Z · 1 min ago', popup.status());
      state.pixels = CARD;
      state.reply = { stamp: 'Sat, 02 Jan 2027 12:00:00 GMT' };
      await again();
      check('one that goes down keeps its last picture, with that picture\'s time',
        !popup.img().hidden && popup.status() === '11:59Z · 1 min ago · camera unavailable',
        popup.status());
      const usgs = await watch({ ...PAIR, views: PAIR.views.slice(0, 1) }, { pixels: CARD });
      check('only Caltrans has the card', usgs.state.read === 0 && !usgs.popup.img().hidden);
    }

    console.log('\na server that fails:');
    for (const [what, reply] of [['refuses', { status: 503 }], ['is gone', { status: 404 }],
      ['can\'t be reached', { error: new TypeError('Failed to fetch') }]]) {
      const { state, popup, again } = await watch(SITE, { reply });
      check(`one that ${what}`, popup.status() === 'no picture' && popup.link().hidden,
        popup.status());
      state.reply = {};
      await again();
      check('...is asked again', popup.status() === '11:58Z · 2 min ago', popup.status());
      state.reply = reply;
      await again();
      check('...and the picture stays when it fails later',
        popup.status() === '11:58Z · 2 min ago · no newer picture' && !popup.img().hidden,
        popup.status());
    }
    {
      const { popup } = await watch(SITE, { reply: { stamp: null } });
      check('a picture without a time is shown without one',
        !popup.img().hidden && popup.status() === '', popup.status());
      const odd = await watch(SITE, { reply: { stamp: 'yesterday' } });
      check('...and so is one with a time that can\'t be read',
        !odd.popup.img().hidden && odd.popup.status() === '');
    }

    console.log('\na slow server:');
    {
      let arrive;
      const wait = new Promise((done) => { arrive = done; });
      const before = made.length;
      const { state, popup, stop, again } = await watch(SITE, { reply: { wait } });
      await again();
      await again();
      check('there is one request at a time', state.asked.length === 1);
      stop();
      check('closing the popup ends the request', state.asked[0].init.signal.aborted);
      arrive();
      await settle();
      check('...and a late answer makes nothing', made.length === before
        && popup.status() === 'loading…');
    }
    {
      const { state, popup } = await watch(PAIR);
      check('each view has its own picture', state.asked.length === 2
        && popup.img(0).src !== popup.img(1).src && popup.status(1) === '11:58Z · 2 min ago');
    }
  } finally {
    URL.createObjectURL = real.make;
    URL.revokeObjectURL = real.free;
    console.warn = real.warn;
  }
}

async function testLayer(check, { layer, list }) {
  console.log('\nthe marker:');
  const fakeMap = () => {
    const held = { layers: {}, sources: {}, images: {} };
    return {
      held, getSource: (id) => held.sources[id],
      addSource: (id, s) => { held.sources[id] = s; },
      addLayer: (l, before) => { held.layers[l.id] = { ...l, before }; },
      hasImage: (id) => id in held.images,
      addImage: (id, image, options) => {
        if (id in held.images) throw new Error('An image with this name already exists.');
        held.images[id] = { image, options };
      }
    };
  };
  const ctx = (map, over = {}) => ({ map, theme: 'dark', enabled: true, alive: () => true,
    before: (id) => `under:${id}`, ...over });
  const asked = [];
  const fetcher = async (url) => { asked.push(url); return { ok: true, json: async () => list }; };
  const draw = async (svg) => svg;
  const mod = layer.camerasLayer({ profile: 'aqpi', fetcher, draw });
  const map = fakeMap();
  await mod.build(ctx(map));
  const marker = map.held.layers['camera-marker'];
  check('it is drawn from the profile\'s file', asked.join() === '/data/cameras-aqpi.json'
    && map.held.sources.cameras.data === list);
  check('...in its place in the stack', marker.before === 'under:camera-marker');
  check('...with an image that is on the map', marker.layout['icon-image'] in map.held.images);
  check('the module names all that it adds', mod.layers.join() === 'camera-marker'
    && mod.sources.join() === 'cameras');

  delete map.held.sources.cameras;
  await mod.build(ctx(map));
  check('turned off and on, it fetches nothing and adds no second image',
    asked.length === 1 && !!map.held.sources.cameras);
  const light = fakeMap();
  await mod.build(ctx(light, { theme: 'light' }));
  check('the light map has its own colors', layer.cameraSvg('light') !== layer.cameraSvg('dark')
    && 'camera-light' in light.held.images
    && light.held.layers['camera-marker'].paint['text-color'] !== marker.paint['text-color']);

  const late = fakeMap();
  await mod.build(ctx(late, { alive: () => false }));
  check('a replaced style is left alone', Object.keys(late.held.layers).length === 0);
  const early = fakeMap();
  await layer.camerasLayer({ profile: '', fetcher, draw }).build(ctx(early));
  check('no profile yet, no request', asked.length === 1
    && Object.keys(early.held.sources).length === 0);
  let failed = '';
  const broken = layer.camerasLayer({ profile: 'aqpi', draw,
    fetcher: async () => ({ ok: false, status: 404 }) });
  await broken.build(ctx(fakeMap())).catch((e) => { failed = e.message; });
  check('a missing file is an error and not an empty layer', failed.includes('404'), failed);
}

export async function runTests(mods) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail && !cond ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  testList(check, mods);
  testPopup(check, mods);
  testTime(check, mods);
  testCard(check, mods);
  testPan(check, mods);
  await testFeed(check, mods);
  await testLayer(check, mods);
  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall camera assertions passed');
  return failures.length ? 1 : 0;
}
