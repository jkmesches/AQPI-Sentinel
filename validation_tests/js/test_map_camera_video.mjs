// Playing a camera's live video: starting, failing, standing still, and leaving the page.
//
// Run:  node validation_tests/js/run_map_camera_video.mjs
import { mock } from 'node:test';

const URL_A = 'https://v.test/a.m3u8';

/** Let the promises that are ready run. The timers are the test's own. */
const settle = async () => { for (let i = 0; i < 5; i++) await Promise.resolve(); };

/** A video element, a page, and a player whose behavior the test sets. */
function bench({ player, hidden = false, play = async () => {} } = {}) {
  const heard = { video: new Map(), page: new Set() };
  const state = { started: [], unloaded: 0, live: [], fail: null, heard };
  const video = {
    muted: false, paused: false, currentTime: 0, play,
    addEventListener: (type, f) => heard.video.set(type, f),
    removeEventListener: (type) => heard.video.delete(type)
  };
  const page = {
    hidden,
    addEventListener: (_type, f) => heard.page.add(f),
    removeEventListener: (_type, f) => heard.page.delete(f)
  };
  const options = {
    page,
    player: player ?? (async (_video, url, onFail) => {
      state.started.push(url);
      state.fail = onFail;
      return () => { state.unloaded += 1; };
    })
  };
  return {
    state, video, page, options, onLive: (now) => state.live.push(now),
    playing: () => heard.video.get('playing')?.(),
    turn: (off) => { page.hidden = off; for (const f of heard.page) f(); }
  };
}

/** The real player, with a stand-in for hls.js that the runner bundles in its place. */
async function testStream(check, streamPlayer) {
  console.log('\nthe stream:');
  const hls = globalThis.fakeHls = { supported: true, made: [] };
  const calls = [];
  const video = {
    src: '', canPlayType: () => 'maybe', load: () => calls.push('load'),
    addEventListener: (type) => calls.push(`+${type}`),
    removeEventListener: (type) => calls.push(`-${type}`),
    removeAttribute: (name) => { calls.push(`no ${name}`); video.src = ''; }
  };
  let failed = 0;
  const stop = await streamPlayer(video, URL_A, () => { failed += 1; });
  const [player] = hls.made;
  check('hls.js gets the stream and the element', player.url === URL_A && player.video === video);
  player.tell('error', { fatal: false });
  check('an error it gets over is left to it', failed === 0);
  player.tell('error', { fatal: true });
  check('one that ends the stream is reported', failed === 1);
  for (const name of ['manifestLoadPolicy', 'playlistLoadPolicy', 'fragLoadPolicy']) {
    const { errorRetry, timeoutRetry } = player.config[name].default;
    check(`a refused request is made again (${name})`, [errorRetry, timeoutRetry].every((r) =>
      r.maxNumRetry > 0 && r.shouldRetry(r, r.maxNumRetry - 1, false, { code: 403 })
      && !r.shouldRetry(r, r.maxNumRetry, false, { code: 403 })));
  }
  stop();
  check('closing it ends the player', player.destroyed === 1);

  hls.supported = false;
  const end = await streamPlayer(video, URL_A, () => {});
  check('a browser with its own player gets the address', video.src === URL_A
    && hls.made.length === 1 && calls.join() === '+error', calls.join());
  end();
  check('...and lets go of it', calls.join() === '+error,-error,no src,load', calls.join());
  video.canPlayType = () => '';
  check('a browser with neither gets nothing',
    await streamPlayer(video, URL_A, () => {}) === null && video.src === '');
}

export async function runTests({ playLive, streamPlayer, AGAIN_MS }) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail && !cond ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const warn = console.warn;
  console.warn = () => {};
  mock.timers.enable({ apis: ['setInterval', 'setTimeout', 'Date'] });
  try {
    console.log('\nlive video:');
    {
      const b = bench();
      const stop = playLive(b.video, URL_A, b.onLive, b.options);
      await settle();
      check('it starts muted, which a browser needs to let it', b.video.muted
        && b.state.started.join() === URL_A && b.state.live.length === 0);
      b.playing();
      check('it is live once pictures move', b.state.live.join() === 'live');
      for (let i = 0; i < 20; i++) { b.video.currentTime += 5; mock.timers.tick(5_000); }
      check('a video that moves is left alone', b.state.unloaded === 0);
      const clear = globalThis.clearInterval;
      let cleared = 0;
      globalThis.clearInterval = (timer) => { cleared += 1; clear(timer); };
      stop();
      stop();
      globalThis.clearInterval = clear;
      check('closing it unloads the stream once and leaves no listener or timer',
        b.state.unloaded === 1 && cleared === 1
        && b.state.heard.video.size === 0 && b.state.heard.page.size === 0);
      mock.timers.tick(10 * AGAIN_MS);
      await settle();
      check('...and it never starts again', b.state.started.length === 1);
    }
    {
      const b = bench();
      const stop = playLive(b.video, URL_A, b.onLive, b.options);
      await settle();
      b.playing();
      mock.timers.tick(35_000);
      check('one that stands still gives way to the picture',
        b.state.live.at(-1) === 'off' && b.state.unloaded === 1, b.state.live.join());
      mock.timers.tick(AGAIN_MS);
      await settle();
      check('...and is started again after 30 s', b.state.started.length === 2);
      b.state.fail();
      b.state.fail();
      check('a stream that breaks is unloaded once', b.state.unloaded === 2);
      stop();
      mock.timers.tick(10 * AGAIN_MS);
      await settle();
      check('closing it cancels the next start', b.state.started.length === 2);
    }
    {
      const b = bench();
      playLive(b.video, URL_A, b.onLive, b.options);
      await settle();
      b.video.paused = true;
      mock.timers.tick(10 * 60_000);
      check('one the reader paused isn\'t stuck', b.state.unloaded === 0);
    }
    {
      const b = bench();
      playLive(b.video, URL_A, b.onLive, b.options);
      await settle();
      b.playing();
      b.turn(true);
      check('a page out of sight loads nothing', b.state.unloaded === 1);
      mock.timers.tick(10 * AGAIN_MS);
      await settle();
      check('...however long', b.state.started.length === 1);
      b.turn(false);
      await settle();
      check('...and starts from now when it is back', b.state.started.length === 2);
      const c = bench({ hidden: true });
      playLive(c.video, URL_A, c.onLive, c.options);
      await settle();
      check('a page that opens out of sight waits', c.state.started.length === 0);
    }

    console.log('\na browser that can\'t, or won\'t:');
    {
      let looked = 0;
      const b = bench({ player: async () => { looked += 1; return null; } });
      playLive(b.video, URL_A, b.onLive, b.options);
      await settle();
      mock.timers.tick(10 * AGAIN_MS);
      await settle();
      check('without a player, the picture stays', b.state.live.join() === 'off'
        && looked === 1, `${b.state.live.join()} ${looked}`);
      let asked = 0;
      const refuse = (name) => async () => {
        asked += 1;
        throw Object.assign(new Error(name), { name });
      };
      const refused = bench({ play: refuse('NotAllowedError') });
      refused.video.paused = true;
      playLive(refused.video, URL_A, refused.onLive, refused.options);
      await settle();
      mock.timers.tick(10 * AGAIN_MS);
      await settle();
      check('a refusal to start by itself is respected', asked === 1
        && refused.state.unloaded === 0 && refused.state.live.join() === 'waiting',
      `${asked} ${refused.state.live.join()}`);
      refused.playing();
      check('...until the reader starts it', refused.state.live.at(-1) === 'live');
      asked = 0;
      const broken = bench({ play: refuse('NotSupportedError') });
      playLive(broken.video, URL_A, broken.onLive, broken.options);
      await settle();
      check('another failure gives way to the picture', broken.state.live.join() === 'off'
        && broken.state.unloaded === 1, broken.state.live.join());
      mock.timers.tick(AGAIN_MS);
      await settle();
      check('...and is tried again', asked === 2, String(asked));
      let tries = 0;
      const offline = bench({ player: async () => { tries += 1; throw new Error('no chunk'); } });
      playLive(offline.video, URL_A, offline.onLive, offline.options);
      await settle();
      mock.timers.tick(AGAIN_MS);
      await settle();
      check('a player that didn\'t load is tried again', tries === 2, String(tries));
    }
    {
      let ready;
      const b = bench();
      b.options.player = () => new Promise((done) => {
        ready = () => done(() => { b.state.unloaded += 1; });
      });
      const stop = playLive(b.video, URL_A, b.onLive, b.options);
      stop();
      ready();
      await settle();
      check('a player that loads after the popup closed is unloaded', b.state.unloaded === 1);
    }
  } finally {
    mock.timers.reset();
    console.warn = warn;
  }
  await testStream(check, streamPlayer);
  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall camera video assertions passed');
  return failures.length ? 1 : 0;
}
