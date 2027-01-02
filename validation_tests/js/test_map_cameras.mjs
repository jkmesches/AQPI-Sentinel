// The cameras on the map: the list, the popup, its pictures, and the marker.
//
// Run:  node validation_tests/js/run_map_cameras.mjs
import { mock } from 'node:test';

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
  const page = { activeElement: null };
  const boxes = site.views.map(() => {
    const parts = {
      a: { hidden: false }, img: { hidden: true, src: '', decode: async () => {} },
      '[data-camera-status]': { textContent: 'loading…' }, '[data-camera-news]': { textContent: '' }
    };
    return { parts, ownerDocument: page, querySelector: (q) => parts[q] ?? null };
  });
  return {
    boxes, querySelectorAll: () => boxes,
    img: (i = 0) => boxes[i].parts.img, link: (i = 0) => boxes[i].parts.a,
    status: (i = 0) => boxes[i].parts['[data-camera-status]'].textContent,
    news: (i = 0) => boxes[i].parts['[data-camera-news]'].textContent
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
      readPixels: async () => {
        state.read += 1;
        if (!state.pixels) throw new Error('The source image could not be decoded.');
        return state.pixels;
      },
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
  const hosts = (key) => [...new Set(views.flatMap((v) => (v[key] ? [new URL(v[key]).host] : [])))];
  const usgs = 'usgs-nims-images.s3.amazonaws.com';
  check('the pictures and videos come only from the two owners',
    hosts('url').sort().join() === `cwwp2.dot.ca.gov,${usgs}`
    && hosts('thumb').join() === usgs && hosts('video').join() === 'wzmedia.dot.ca.gov');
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
    ['a script address', { views: [{ id: 'x', name: '', url: 'javascript:alert(1)' }] }],
    ['a script as the video',
      { views: [{ id: 'x', name: '', url: 'https://x.test', video: 'javascript:alert(1)' }] }]]) {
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
  // With the bar, white is 79% of this one, which would be too little.
  const withBar = pixels(48, WHITE, NAVY, 0.11);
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
      check('only Caltrans has the card', !usgs.popup.img().hidden
        && usgs.popup.status() === '11:58Z · 2 min ago', usgs.popup.status());
    }
    {
      const site = { ...PAIR, views: PAIR.views.slice(0, 1) };
      const { state, popup, again } = await watch(site, { pixels: null });
      check('an answer that isn\'t a picture is never shown',
        popup.img().hidden && popup.status() === 'no picture', popup.status());
      state.pixels = PICTURE;
      await again();
      state.pixels = null;
      state.reply = { stamp: 'Sat, 02 Jan 2027 11:59:00 GMT' };
      const good = popup.img().src;
      await again();
      check('...and doesn\'t replace a good one', popup.img().src === good
        && popup.status() === '11:58Z · 2 min ago · no newer picture', popup.status());
    }
    {
      const { options } = bench();
      const popup = popupFor(SITE);
      let ready;
      popup.img().decode = () => new Promise((done) => { ready = done; });
      feed.watchCameras(popup, SITE, options);
      await settle();
      check('the empty box keeps its size until the picture has one', popup.img().hidden
        && popup.img().src !== '' && !popup.link().hidden && popup.status() === 'loading…');
      ready();
      await settle();
      check('...and then the picture shows', !popup.img().hidden
        && popup.status() === '11:58Z · 2 min ago', popup.status());
      const fussy = popupFor(SITE);
      fussy.img().decode = async () => { throw new Error('EncodingError'); };
      feed.watchCameras(fussy, SITE, bench().options);
      await settle();
      check('a browser that won\'t say when shows it at once', !fussy.img().hidden);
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

    console.log('\na camera with live video:');
    {
      const live = { ...SITE, views: [{ ...SITE.views[0], video: 'https://v.test/a.m3u8' }] };
      const { state, options } = bench();
      const popup = popupFor(live);
      const video = { hidden: true };
      popup.boxes[0].parts.video = video;
      const played = [];
      let tell;
      const stop = feed.watchCameras(popup, live, { ...options, play: (element, url, onChange) => {
        played.push([element, url]);
        tell = onChange;
        return () => played.push('stopped');
      } });
      const page = popup.boxes[0].ownerDocument;
      for (const part of [video, popup.link()]) part.focus = () => { page.activeElement = part; };
      await settle();
      check('the video is started, and the picture shows until it runs',
        played[0][0] === video && played[0][1] === 'https://v.test/a.m3u8'
        && video.hidden && !popup.link().hidden && popup.status() === '11:58Z · 2 min ago');
      popup.link().focus();
      tell('live');
      check('the video takes the picture\'s place',
        !video.hidden && popup.link().hidden && popup.status() === 'live', popup.status());
      check('...and its keyboard focus', page.activeElement === video);
      check('...and a screen reader is told', popup.news() === 'live', popup.news());
      state.tick();
      await settle();
      check('...and a new round of pictures leaves it there',
        !video.hidden && popup.link().hidden && popup.status() === 'live');
      tell('off');
      check('the picture is back when the video fails',
        video.hidden && !popup.link().hidden && popup.status() === '11:58Z · 2 min ago');
      check('...with the focus, and a screen reader hears no time', popup.news() === ''
        && page.activeElement === popup.link(), popup.news());
      page.activeElement = null;
      tell('live');
      check('a focus elsewhere stays there', page.activeElement === null);
      tell('waiting');
      check('a video the browser won\'t start is there for the reader to start',
        !video.hidden && popup.link().hidden && popup.status() === 'press play for live video',
        popup.status());
      stop();
      check('closing the popup stops it', played.at(-1) === 'stopped');
      const plain = popupFor(SITE);
      feed.watchCameras(plain, SITE, { ...options, play: () => { throw new Error('no'); } })();
      check('a camera without video starts none', true);
    }
  } finally {
    URL.createObjectURL = real.make;
    URL.revokeObjectURL = real.free;
    console.warn = real.warn;
  }
}

/** One request with the browser's own tools, as the map makes it. */
async function testRequest(check, { picture }) {
  console.log('\nasking for a picture:');
  const real = globalThis.fetch;
  const ask = { url: 'https://x.test/a.jpg', mayBeCard: false, stop: new AbortController().signal };
  try {
    globalThis.fetch = function refuse() {
      // A browser's fetch refuses to be a method of anything but the page.
      if (this !== undefined && this !== globalThis) throw new TypeError('Illegal invocation');
      return Promise.resolve({ ok: false, status: 418 });
    };
    const told = await picture.askPicture(ask).catch((e) => e.message);
    check('the browser\'s own fetch takes the request', told === 'HTTP 418', told);

    let signal;
    globalThis.fetch = (_url, init) => new Promise((_done, fail) => {
      signal = init.signal;
      signal.addEventListener('abort', () => fail(signal.reason));
    });
    mock.timers.enable({ apis: ['setTimeout'] });
    let ended = false;
    const hung = picture.askPicture(ask).catch(() => { ended = true; });
    mock.timers.tick(14_999);
    check('a request has 15 s', !signal.aborted);
    mock.timers.tick(1);
    await hung;
    check('...and no longer', signal.aborted && ended);
  } finally {
    mock.timers.reset();
    globalThis.fetch = real;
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
  const tools = { fetcher: () => new Promise(() => {}), readPixels: null };
  const mod = layer.camerasLayer({ profile: 'aqpi', fetcher, draw, tools });
  const map = fakeMap();
  await mod.build(ctx(map));
  const marker = map.held.layers['camera-marker'];
  check('it is drawn from the profile\'s file', asked.join() === '/data/cameras-aqpi.json'
    && map.held.sources.cameras.data.features.length === list.features.length);
  check('...in its place in the stack', marker.before === 'under:camera-marker');
  const drawn = Object.values(map.held.images).map((i) => i.image);
  check('...with a different image for each kind and age', drawn.length === 6
    && new Set(drawn).size === 6, String(drawn.length));
  const [how, ...parts] = marker.layout['icon-image'];
  const iconOf = (props) => parts.map((p) => (Array.isArray(p) ? props[p[1]] : p)).join('');
  const shown = map.held.sources.cameras.data.features.map((f) => f.properties);
  check('...and each marker names one that is on the map', how === 'concat'
    && shown.every((p) => iconOf(p) in map.held.images), iconOf(shown[0]));
  check('a place with a video has the video camera, and the others the photo camera',
    shown.every((p) => (p.kind === 'video') === p.views.some((v) => 'video' in v))
    && new Set(shown.map((p) => p.kind)).size === 2);
  const pathOf = (id) => layer.CAMERA_KINDS.find((k) => k.id === id).path;
  check('the key\'s shapes are the ones on the map', ['video', 'photo'].every((kind) =>
    map.held.images[`camera-dark-${kind}-new`].image.includes(`d="${pathOf(kind)}"`))
    && pathOf('video').split('M').length === 2 && pathOf('photo').split('M').length === 3);
  const sortKey = marker.layout['symbol-sort-key'];
  const rank = (age) =>
    (sortKey.includes(age) ? sortKey[sortKey.indexOf(age) + 1] : sortKey.at(-1));
  check('a newer picture\'s marker is on top',
    rank('new') > rank('today') && rank('today') > rank('old'), JSON.stringify(sortKey));
  check('the module names all that it adds', mod.layers.join() === 'camera-marker'
    && mod.sources.join() === 'cameras');

  delete map.held.sources.cameras;
  await mod.build(ctx(map));
  check('turned off and on, it fetches nothing and adds no second image',
    asked.length === 1 && !!map.held.sources.cameras);
  const light = fakeMap();
  await mod.build(ctx(light, { theme: 'light' }));
  check('the light map has its own colors',
    layer.cameraSvg('light', 'photo', 'new') !== layer.cameraSvg('dark', 'photo', 'new')
    && 'camera-light-video-new' in light.held.images
    && light.held.layers['camera-marker'].paint['text-color'] !== marker.paint['text-color']);

  const late = fakeMap();
  await mod.build(ctx(late, { alive: () => false }));
  check('a replaced style is left alone', Object.keys(late.held.layers).length === 0);
  const early = fakeMap();
  await layer.camerasLayer({ profile: '', fetcher, draw, tools }).build(ctx(early));
  check('no profile yet, no request', asked.length === 1
    && Object.keys(early.held.sources).length === 0);
  let failed = '';
  const broken = layer.camerasLayer({ profile: 'aqpi', draw, tools,
    fetcher: async () => ({ ok: false, status: 404 }) });
  await broken.build(ctx(fakeMap())).catch((e) => { failed = e.message; });
  check('a missing file is an error and not an empty layer', failed.includes('404'), failed);
}

/** The shade of each marker, as the layer hands it to the map. */
async function testShades(check, { ages, layer }) {
  console.log('\nthe shade of a marker:');
  const HOUR = 3_600_000;
  for (const [what, hours, age] of [['a picture of now', 0, 'new'],
    ['one from a clock that runs ahead', -1, 'new'], ['one just under 90 minutes', 1.49, 'new'],
    ['one of 90 minutes', 1.5, 'today'], ['one just under a day', 23.99, 'today'],
    ['one of a day', 24, 'old']]) {
    check(`${what} is ${age}`, ages.ageOf(T0 - hours * HOUR, T0) === age);
  }
  check('one without a time is old', ages.ageOf(null, T0) === 'old');

  const stamp = (hours) => new Date(T0 - hours * HOUR).toUTCString();
  const servers = {};
  const calls = [];
  const tools = {
    fetcher: async (url) => {
      calls.push(url);
      const { hours, card = false, down = false } = servers[url] ?? { down: true };
      if (down) throw new TypeError('Failed to fetch');
      return { ok: true, status: 200, body: { cancel: async () => {} }, blob: async () => card,
        headers: { get: () => stamp(hours) } };
    },
    readPixels: async (card) => (card ? CARD : PICTURE)
  };
  const warn = console.warn;
  console.warn = () => {};
  try {
    const known = new ages.CameraAges(tools);
    check('a camera nobody asked yet is in between', known.of(SITE, T0) === 'today');
    const [one] = SITE.views;
    servers[one.url] = { hours: 0.1, card: true };
    await known.refresh([SITE]);
    check('a camera that is down is old, though its card is new', known.of(SITE, T0) === 'old');
    servers[one.url] = { hours: 0.05 };
    await known.refresh([SITE]);
    check('...and new again when it is back', known.of(SITE, T0) === 'new');
    servers[one.url] = { down: true };
    await known.refresh([SITE]);
    check('one that can\'t be reached keeps its picture\'s age', known.someFailed
      && known.of(SITE, T0) === 'new' && known.of(SITE, T0 + 2 * HOUR) === 'today');

    const pair = { ...PAIR, views: PAIR.views.map((v) => ({ ...v, thumb: `${v.url}?small` })) };
    const [up, down] = pair.views;
    servers[up.thumb] = { hours: 50 };
    calls.length = 0;
    const half = new ages.CameraAges(tools);
    await half.refresh([pair]);
    check('a place isn\'t old while one of its cameras is unheard of',
      half.of(pair, T0) === 'today');
    servers[down.thumb] = { hours: 1 };
    calls.length = 0;
    let heard = 0;
    await half.refresh([pair], { failedOnly: true, onAnswer: () => { heard += 1; } });
    check('a place is as new as its newest camera', half.of(pair, T0) === 'new');
    check('only the one that failed was asked again', calls.join() === down.thumb
      && heard === 1 && !half.someFailed, calls.join());
    check('the small copy is enough', calls.every((url) => url.endsWith('?small')));
    const lost = new ages.CameraAges(tools);
    const gone = { ...SITE, views: [{ ...one, url: 'https://x.test/none' }] };
    await lost.refresh([gone]);
    check('one miss can be a slow line', lost.of(gone, T0) === 'today');
    await lost.refresh([gone]);
    check('one that never answered is old', lost.of(gone, T0) === 'old');

    let now = T0;
    const shown = [];
    const source = { setData: (data) => shown.push(data.features.map((f) => f.properties.age)) };
    const file = { type: 'FeatureCollection', features: [
      { type: 'Feature', geometry: null, properties: SITE }] };
    const held = {};
    const map = { getSource: (id) => held[id], addSource: (id) => { held[id] = source; },
      addLayer: () => {}, hasImage: () => true };
    servers[one.url] = { hours: 0 };
    const mod = layer.camerasLayer({ profile: 'aqpi', draw: async () => null, tools,
      now: () => now, fetcher: async () => ({ ok: true, json: async () => file }) });
    await mod.refresh(map, () => true);
    check('a layer that is off asks nobody', shown.length === 0);
    calls.length = 0;
    await mod.build({ map, theme: 'dark', alive: () => true, before: () => undefined });
    await settle();
    check('the markers get their shades as soon as the cameras answer',
      shown.at(-1)?.join() === 'new', shown.join('|'));
    now += 5 * 60_000 - 1;
    await mod.refresh(map, () => true);
    check('they are not asked again within 5 minutes', calls.length === 1);
    now += 1;
    await mod.refresh(map, () => true);
    check('...and are after them', calls.length === 2);
    now -= 24 * HOUR;
    await mod.refresh(map, () => true);
    check('a clock that was set back doesn\'t stop the rounds', calls.length === 3);
    now += 24 * HOUR;
    servers[one.url] = { down: true };
    now += 2 * HOUR;
    await mod.refresh(map, () => true);
    check('a picture goes on aging when its camera stops', calls.length === 4
      && shown.at(-1).join() === 'today', shown.at(-1).join());
    now += 60_000;
    await mod.refresh(map, () => true);
    check('one that didn\'t answer is asked again at the next look', calls.length === 5);
    now += HOUR;
    let alive = true;
    const late = mod.refresh(map, () => alive);
    const count = shown.length;
    alive = false;
    await late;
    check('a map that is gone is left alone', shown.length === count);
    delete held.cameras;
    calls.length = 0;
    now += HOUR;
    await mod.refresh(map, () => true);
    check('a layer that was turned off asks nobody', calls.length === 0);
    await testSlowRound(check, { layer });
  } finally {
    console.warn = warn;
  }
}

/** A round with one slow camera, and a new style in the middle of it. */
async function testSlowRound(check, { layer }) {
  const site = (id) =>
    ({ ...SITE, name: id, views: [{ ...SITE.views[0], id, url: `https://x.test/${id}` }] });
  const file = { type: 'FeatureCollection', features: ['quick', 'slow'].map((id) =>
    ({ type: 'Feature', geometry: null, properties: site(id) })) };
  let arrive;
  const tools = {
    fetcher: async (url) => {
      if (url.endsWith('slow')) await new Promise((done) => { arrive = done; });
      return { ok: true, status: 200, blob: async () => null,
        headers: { get: () => new Date(T0).toUTCString() } };
    },
    readPixels: async () => PICTURE
  };
  const styled = () => {
    const held = {};
    const seen = [];
    return { seen, getSource: (id) => held[id], addLayer: () => {}, hasImage: () => true,
      addSource: (id) => {
        held[id] = { setData: (d) => seen.push(d.features.map((f) => f.properties.age).join()) };
      } };
  };
  const mod = layer.camerasLayer({ profile: 'aqpi', draw: async () => null, tools, now: () => T0,
    fetcher: async () => ({ ok: true, json: async () => file }) });
  const first = styled();
  let alive = true;
  await mod.build({ map: first, theme: 'dark', alive: () => alive, before: () => undefined });
  await settle();
  check('a slow camera doesn\'t hold back the others', first.seen.at(-1) === 'new,today',
    first.seen.join('|'));
  alive = false;
  const second = styled();
  await mod.build({ map: second, theme: 'light', alive: () => true, before: () => undefined });
  check('a new style starts with what is known', second.seen.at(-1) === 'new,today',
    second.seen.join('|'));
  const before = first.seen.length;
  arrive();
  await settle();
  check('...and gets the late answer of the round before it', second.seen.at(-1) === 'new,new'
    && first.seen.length === before, second.seen.join('|'));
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
  await testRequest(check, mods);
  await testLayer(check, mods);
  await testShades(check, mods);
  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall camera assertions passed');
  return failures.length ? 1 : 0;
}
