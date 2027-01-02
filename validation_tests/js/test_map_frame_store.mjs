// Loading the map's frames ahead of the time they are shown.
//
// Run:  node validation_tests/js/run_map_frame_store.mjs
//
// The network and the decoder are faked and finish when the test says so, so
// the order of the downloads and the memory limits are checked exactly.

/** A network and a decoder the test drives by hand. */
function fakes({ size = 10, width = 1, height = 1 } = {}) {
  const f = {
    asked: [], aborted: [], decoded: [], closed: [], clock: 0,
    open: new Map(), decoding: new Map(), sizes: new Map(), autoDecode: true,
    source: {
      now: () => f.clock,
      fetchFile: (url, signal) => new Promise((resolve, reject) => {
        f.asked.push(url);
        f.open.set(url, { resolve, reject });
        signal.addEventListener('abort', () => {
          f.aborted.push(url);
          f.open.delete(url);
          reject(new Error('aborted'));
        });
      }),
      decode: (file) => new Promise((resolve, reject) => {
        const done = () => {
          f.decoded.push(file.url);
          const p = { width, height, url: file.url, isClosed: false,
            close() { p.isClosed = true; f.closed.push(file.url); } };
          resolve(p);
        };
        if (f.autoDecode) done();
        else f.decoding.set(file.url, { done, reject });
      })
    },
    async land(url) {
      const o = f.open.get(url);
      if (!o) throw new Error(`${url} is not being downloaded`);
      f.open.delete(url);
      o.resolve({ url, size: f.sizes.get(url) ?? size });
      await settle();
    },
    async fail(url) {
      const o = f.open.get(url);
      f.open.delete(url);
      o.reject(new Error('HTTP 502'));
      await settle();
    },
    /** Land every download there is until no more start. */
    async landAll(limit = 500) {
      for (let i = 0; i < limit; i++) {
        const next = f.open.keys().next().value;
        if (next === undefined) return i;
        await f.land(next);
      }
      throw new Error(`still downloading after ${limit}`);
    }
  };
  return f;
}

const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
const refs = (...names) => names.map((n) => ({ key: n, url: n }));
const LIMITS = { fileBytes: 1e6, pictureBytes: 1e6, aheadDownloads: 2, retryMs: 1000 };

export async function runTests(mod) {
  const { FrameStore, frameAddress, frameKeyOf, loadOrder } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  (${detail})` : ''}`);
    if (!cond) failures.push(label);
  };

  console.log('frames are downloaded ahead, soonest first:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('1', '2', '3', '4'));
    check('no more than the limit at once', f.asked.join() === '1,2', f.asked.join());
    await f.land('1');
    check('the next starts when one lands', f.asked.join() === '1,2,3', f.asked.join());
    check('a downloaded frame is ready', s.has('1') && !s.has('3'));
    await f.landAll();
    check('the whole loop comes in', ['1', '2', '3', '4'].every((k) => s.has(k)));
    s.plan('a', refs('2', '3', '4', '1'));
    await settle();
    check('moving on by a step downloads nothing again', f.asked.length === 4, f.asked.join());
  }

  console.log('\na frame that is due goes ahead of the line:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('1', '2', '3', '4', '5'));
    const due = s.request('comp', { key: '5', url: '5' });
    check('it starts at once', f.asked.includes('5'));
    await f.land('1');
    check('nothing else starts while it loads', f.asked.join() === '1,2,5', f.asked.join());
    await f.land('5');
    const got = await due;
    check('it arrives decoded', got.key === '5' && got.picture.url === '5');
    await settle();
    check('the line goes on after it', f.asked.includes('3'), f.asked.join());
  }

  console.log('\na frame is downloaded and decoded once, however many ask:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('1'));
    const [x, y] = [s.request('left', { key: '1', url: '1' }), s.load({ key: '1', url: '1' })];
    await f.land('1');
    check('both get the same picture', (await x).picture === (await y).picture);
    check('one download', f.asked.length === 1, f.asked.join());
    check('one decode', f.decoded.length === 1, f.decoded.join());
  }

  console.log('\na change of product stops the old loop:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('old1', 'old2', 'old3'));
    s.plan('a', refs('new1', 'new2'));
    await settle();
    check('the old downloads are stopped', f.aborted.join() === 'old1,old2', f.aborted.join());
    check('the new ones start', f.asked.slice(2).join() === 'new1,new2', f.asked.join());
    s.plan('a', refs('old1'));
    await settle();
    check('a stopped frame can be asked for again', f.open.has('old1'));
    await f.land('old1');
    check('...and arrives', s.has('old1'));
  }

  console.log('\na frame someone waits for is not stopped with the rest:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('1', '2'));
    const due = s.request('comp', { key: '1', url: '1' });
    s.plan('a', refs('3'));
    check('it is still coming', f.aborted.join() === '2', f.aborted.join());
    await f.land('1');
    check('...and arrives', (await due).key === '1');
  }

  console.log('\ntwo panes share the store:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, { ...LIMITS, aheadDownloads: 9 });
    s.plan('left', refs('same', 'l2', 'l3'));
    s.plan('right', refs('same', 'r2', 'r3'));
    check('they take turns, and a shared frame comes once',
      new Set(f.asked).size === 5 && f.asked.length === 5, f.asked.join());
    s.plan('right', []);
    await settle();
    check('closing one leaves the other\'s downloads alone',
      f.aborted.join() === 'r2,r3', f.aborted.join());
  }

  console.log('\na frame that fails is reported, and not asked for over and over:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    const due = s.request('comp', { key: '1', url: '1' }).then(() => 'came', (e) => e.message);
    await f.fail('1');
    check('the caller hears why', (await due) === 'HTTP 502');
    s.plan('a', refs('1', '2'));
    await settle();
    check('the line passes over it', f.asked.join() === '1,2', f.asked.join());
    f.clock = 1001;
    s.plan('a', refs('1', '2'));
    check('...for a while', f.asked.join() === '1,2,1', f.asked.join());
    const again = s.request('comp', { key: '1', url: '1' });
    await f.land('1');
    check('a later try can work', (await again).key === '1');
  }

  console.log('\na file that is no picture is not kept:');
  {
    const f = fakes();
    f.autoDecode = false;
    const s = new FrameStore(f.source, LIMITS);
    const due = s.load({ key: '1', url: '1' }).then(() => 'came', (e) => e.message);
    await f.land('1');
    f.decoding.get('1').reject(new Error('bad picture'));
    check('the caller hears why', (await due) === 'bad picture');
    check('it does not count as ready', !s.has('1') && s.held.fileBytes === 0);
  }

  console.log('\ndecoded pictures stay under their limit, and loading settles:');
  {
    // Each picture is 400 bytes, so three fit.
    const f = fakes({ width: 10, height: 10 });
    const s = new FrameStore(f.source, { ...LIMITS, pictureBytes: 1300 });
    s.plan('a', refs('1', '2', '3', '4', '5', '6'));
    await f.landAll();
    await settle();
    check('the nearest three are decoded', f.decoded.join() === '1,2,3', f.decoded.join());
    check('nothing was decoded to be thrown away', f.closed.length === 0, f.closed.join());
    await s.request('comp', { key: '2', url: '2' });
    s.show('comp', '2');
    s.plan('a', refs('2', '3', '4', '5', '6', '1'));
    await settle();
    check('a step on decodes one more', f.decoded.join() === '1,2,3,4', f.decoded.join());
    check('...and drops the one needed last', f.closed.join() === '1', f.closed.join());
    check('the total is right', s.held.pictureBytes === 1200, String(s.held.pictureBytes));
  }

  console.log('\npictures of different sizes settle too:');
  {
    // The estimate for an unseen frame is wrong here on purpose.
    const f = fakes();
    const big = new Set(['3', '4', '5']);
    f.source.decode = async (file) => {
      f.decoded.push(file.url);
      const side = big.has(file.url) ? 20 : 5;
      return { width: side, height: side, url: file.url, close() { f.closed.push(file.url); } };
    };
    const s = new FrameStore(f.source, { ...LIMITS, pictureBytes: 3000 });
    s.plan('a', refs('1', '2', '3', '4', '5', '6', '7', '8'));
    await f.landAll();
    for (let i = 0; i < 50; i++) await settle();
    check('each is decoded at most twice', f.decoded.length <= 16, String(f.decoded.length));
    const before = f.decoded.length;
    for (let i = 0; i < 50; i++) await settle();
    check('and then it rests', f.decoded.length === before, `${before} then ${f.decoded.length}`);
    check('under the limit', s.held.pictureBytes <= 3000, String(s.held.pictureBytes));
  }

  console.log('\nfiles stay under their limit, and downloading settles:');
  {
    const f = fakes({ size: 100 });
    f.sizes.set('5', 350);
    const s = new FrameStore(f.source, { ...LIMITS, fileBytes: 450 });
    s.plan('a', refs('1', '2', '3', '4', '5', '6', '7', '8'));
    const n = await f.landAll();
    check('it stops asking', n <= 10, String(n));
    check('under the limit', s.held.fileBytes <= 450, String(s.held.fileBytes));
    check('the nearest are held', ['1', '2', '3', '4'].every((k) => s.has(k)));
    s.plan('a', refs('x', 'y'));
    await f.landAll();
    check('a new loop pushes the old one out', s.has('x') && s.has('y'));
  }

  console.log('\na picture on screen is never closed:');
  {
    // One picture fits.
    const f = fakes({ width: 10, height: 10 });
    const s = new FrameStore(f.source, { ...LIMITS, pictureBytes: 400 });
    const load = async (slot, key) => {
      const p = s.request(slot, { key, url: key });
      await f.land(key);
      return (await p).picture;
    };
    const comp = await load('comp', 'c1');
    s.show('comp', 'c1');
    const radar = await load('radar', 'r1');
    check('two layers hold two pictures past the limit', !comp.isClosed && !radar.isClosed);
    s.show('radar', 'r1');
    const next = await load('comp', 'c2');
    check('the one being replaced stays until the swap', !comp.isClosed && !next.isClosed);
    s.show('comp', 'c2');
    check('...and goes at it', comp.isClosed && !next.isClosed && !radar.isClosed);
    s.release('radar');
    check('a layer turned off lets go', radar.isClosed && !next.isClosed);
  }

  console.log('\na picture held far down the line does not keep the decoder busy:');
  {
    // Three pictures fit. A radar that failed near step 1 still shows step 6.
    for (const held of ['shown', 'next']) {
      const f = fakes({ width: 10, height: 10 });
      const s = new FrameStore(f.source, { ...LIMITS, pictureBytes: 1300 });
      const far = s.request('radar', { key: '6', url: '6' });
      await f.land('6');
      await far;
      if (held === 'shown') s.show('radar', '6');
      s.plan('a', refs('1', '2', '3', '4', '5', '6', '7', '8'));
      await f.landAll();
      for (let i = 0; i < 50; i++) await settle();
      check(`held as ${held}, the two nearest are decoded beside it`,
        f.decoded.join() === '6,1,2', f.decoded.join());
      check('...and none is thrown away', f.closed.length === 0, f.closed.join());
    }
  }

  console.log('\na frame about to be shown is safe, and is let go when it is not needed:');
  {
    const f = fakes({ width: 10, height: 10 });
    const s = new FrameStore(f.source, { ...LIMITS, pictureBytes: 400 });
    const load = async (slot, key) => {
      const p = s.request(slot, { key, url: key });
      await f.land(key);
      return (await p).picture;
    };
    await load('comp', 'c1');
    s.show('comp', 'c1');
    const next = await load('comp', 'c2');
    await load('radar', 'r1');
    check('another layer coming in leaves it alone', !next.isClosed);
    s.stay('comp');
    check('staying with the old one lets it go', next.isClosed);
    s.stay('nobody');
    check('a slot that never was is no error', true);
  }

  console.log('\na download nobody waits for anymore is stopped:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    const ask = (slot, key) => s.request(slot, { key, url: key }).then(() => 'came', () => 'left');
    s.plan('a', refs('1'));
    const hung = ask('comp', '1');
    s.release('comp');
    check('a planned one goes on', f.aborted.length === 0);
    s.plan('a', []);
    check('a map that goes away stops its own', f.aborted.join() === '1', f.aborted.join());
    check('...and the caller hears of it', (await hung) === 'left');
    const again = ask('comp', '1');
    check('the next map starts a new one', f.asked.join() === '1,1', f.asked.join());
    await f.land('1');
    check('...which arrives', (await again) === 'came');

    const first = ask('comp', '2');
    const second = ask('comp', '3');
    check('a slot that moves on stops the one before', (await first) === 'left');
    const loose = s.load({ key: '4', url: '4' }).then(() => 'came', () => 'left');
    ask('comp', '5');
    check('...but not one that somebody else loads',
      (await second) === 'left' && f.open.has('4'));
    await f.land('4');
    check('...which arrives', (await loose) === 'came');

    const gone = new AbortController();
    const [one, other] = [gone.signal, undefined].map((signal) =>
      s.load({ key: '6', url: '6' }, signal).then(() => 'came', () => 'left'));
    gone.abort();
    check('one of two callers leaving stops nothing', f.open.has('6'));
    await f.land('6');
    check('...and the other gets its frame', (await one) === 'came' && (await other) === 'came');
    const last = new AbortController();
    const alone = s.load({ key: '7', url: '7' }, last.signal).then(() => 'came', () => 'left');
    last.abort();
    check('the only caller leaving stops it', (await alone) === 'left' && !f.open.has('7'));
  }

  console.log('\na step counts as ready when nothing is left to wait for:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, { ...LIMITS, aheadDownloads: 9 });
    let told = 0;
    s.onChange(() => { told++; });
    s.plan('a', refs('c1', 'r1', 'c2', 'r2'));
    check('not while it loads', !s.covers(refs('c1', 'r1'), true));
    await f.land('c1');
    check('not with a layer to come', !s.covers(refs('c1', 'r1'), true));
    told = 0;
    await f.fail('r1');
    check('a layer that failed is done without', s.covers(refs('c1', 'r1'), true));
    check('...and the page is told', told === 1, String(told));
    await f.fail('c2');
    await f.land('r2');
    check('the composite is not done without', !s.covers(refs('c2', 'r2'), true));
    check('radars on their own are', s.covers(refs('c2', 'r2'), false));
    check('a step with nothing is not ready',
      !s.covers([], false) && !s.covers(refs('r1'), false));
  }

  console.log('\na file that will not decode is not loaded ahead over and over:');
  {
    const f = fakes();
    f.source.decode = async (file) => { f.decoded.push(file.url); throw new Error('bad'); };
    const s = new FrameStore(f.source, LIMITS);
    s.plan('a', refs('1'));
    for (let i = 0; i < 20 && f.open.size > 0; i++) await f.land('1');
    check('once', f.asked.length === 1 && f.decoded.length === 1,
      `${f.asked.length} downloads, ${f.decoded.length} decodes`);
    s.plan('a', refs('x'));
    s.plan('a', refs('1'));
    check('planned anew, it gets another try', f.asked.filter((u) => u === '1').length === 2,
      f.asked.join());
  }

  console.log('\nclearing lets go of everything:');
  {
    const f = fakes();
    const s = new FrameStore(f.source, LIMITS);
    let told = 0;
    const stop = s.onChange(() => { told++; });
    s.plan('a', refs('1', '2', '3'));
    await f.land('1');
    check('arrivals are announced', told > 0, String(told));
    s.clear();
    await settle();
    check('downloads stop', f.open.size === 0);
    check('pictures are closed', f.closed.join() === '1', f.closed.join());
    check('nothing is counted', Object.values(s.held).every((v) => v === 0),
      JSON.stringify(s.held));
    stop();
    told = 0;
    s.plan('a', refs('9'));
    await f.land('9');
    check('an ended subscription is quiet', told === 0, String(told));
  }

  console.log('\nthe order follows the playhead:');
  {
    check('playing, the order they play in', loadOrder(3, 5, true).join() === '3,4,0,1,2',
      loadOrder(3, 5, true).join());
    check('at rest, the nearest on both sides', loadOrder(4, 5, false).join() === '4,0,3,1,2',
      loadOrder(4, 5, false).join());
    for (const [n, play] of [[1, true], [2, false], [6, false], [31, true], [31, false]]) {
      const o = loadOrder(n - 1, n, play);
      check(`every frame of ${n} once, ${play ? 'playing' : 'at rest'}`,
        o.length === n && new Set(o).size === n, o.join());
    }
    check('no frames, no order', loadOrder(-1, 0, false).length === 0);
    check('no position starts at the first', loadOrder(-1, 3, true).join() === '0,1,2');
  }

  console.log('\nan address names its frame:');
  {
    const key = '/api/upstream/x.png?frame=a%2Fb.png&unit=in%2Fh';
    check('there and back', frameKeyOf(frameAddress(key)) === key, frameAddress(key));
    check('MapLibre finds the scheme before ://',
      frameAddress(key).split('://')[0] === mod.FRAME_SCHEME);
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall frame-store assertions passed');
  return failures.length ? 1 : 0;
}
