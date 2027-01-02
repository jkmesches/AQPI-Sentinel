// How the page's frame store reaches the network and MapLibre.
//
// Run:  node validation_tests/js/run_map_browser_frames.mjs
//
// The network, the decoder, and the timer are faked. The frame store behind them is the real one.

/** A network whose next answer the test sets, and a timer it fires by hand. */
function fakes() {
  const f = { asked: [], answer: null, late: null, timers: new Set() };
  globalThis.fetch = (url, { signal, headers }) => {
    f.asked.push({ url, accept: headers.accept });
    return new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => { reject(signal.reason); });
      if (f.answer) resolve(f.answer.clone());
    });
  };
  globalThis.createImageBitmap = async (file) => ({ width: 2, height: 2, file, close() {} });
  globalThis.setTimeout = (fn, ms) => {
    const timer = { fn, ms };
    f.timers.add(timer);
    return timer;
  };
  globalThis.clearTimeout = (timer) => { f.timers.delete(timer); };
  return f;
}

const reply = (type, status = 200) =>
  new Response(new Blob(['x'], { type }), { status, headers: { 'content-type': type } });
const outcome = (promise) => promise.then(() => 'came', (e) => e?.message ?? String(e));

export async function runTests(mod) {
  const { frameStore, sampled, sourceUrl } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  (${detail})` : ''}`);
    if (!cond) failures.push(label);
  };
  const f = fakes();
  const store = frameStore();
  const load = (key) => store.load({ key, url: `/${key}` });

  console.log('a frame is a picture, or it is refused:');
  f.answer = reply('image/webp');
  const frame = await load('a');
  check('WebP is asked for first', f.asked[0].accept.startsWith('image/webp'), f.asked[0].accept);
  check('the readout gets the same picture', sampled(frame).image === frame.picture);
  check('no timer is left behind', f.timers.size === 0, String(f.timers.size));
  f.answer = reply('image/png', 502);
  check('an error is no picture', (await outcome(load('b'))) === 'HTTP 502');
  f.answer = reply('text/html');
  check('nor is a page', (await outcome(load('c'))) === 'not a picture: text/html');
  check('the page has one store', frameStore() === store);

  console.log('\na download that hangs is given up:');
  f.answer = null;
  const hung = outcome(load('d'));
  await Promise.resolve();
  const [timer] = f.timers;
  check('after 20 seconds', timer.ms === 20_000, String(timer.ms));
  timer.fn();
  check('and the caller hears why', (await hung) === 'the frame took too long');

  console.log('\nMapLibre takes its pictures from the store:');
  const { scheme, handler } = globalThis.__protocol;
  const ask = (url) => handler({ url }, new AbortController());
  f.answer = reply('image/png');
  const url = sourceUrl({ key: 'e?frame=x%2Fy', url: '/e' });
  check('the address has the scheme', url.startsWith(`${scheme}://`), url);
  check('the picture arrives', (await ask(url)).data.width === 2);
  check('a frame no source was given is refused',
    (await outcome(ask(`${scheme}://nobody`))) === 'no such frame: nobody');
  for (let i = 0; i < 2_000; i++) sourceUrl({ key: `n${i}`, url: `/n${i}` });
  check('the oldest address is forgotten past 2,000',
    (await outcome(ask(url))).startsWith('no such frame'));
  check('...and the newest is not', (await outcome(ask(`${scheme}://n1999`))) === 'came');

  f.answer = null;
  const gone = new AbortController();
  const left = outcome(handler({ url: sourceUrl({ key: 'g', url: '/g' }) }, gone));
  await Promise.resolve();
  gone.abort();
  check('a map that goes away stops its download', (await left) !== 'came');

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall browser-frame assertions passed');
  return failures.length ? 1 : 0;
}
