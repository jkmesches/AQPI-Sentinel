// Holding the current frame's pixels for the cursor readout.
//
// Run:  node validation_tests/js/run_map_sampler.mjs
//
// The canvas is faked here, since node has none. What the fake cannot check
// is whether a real canvas draws the image correctly, which is the browser's
// job and is covered by shoot_readout.py against the deployed console.
//
// What it does check is the part that would otherwise produce a wrong number
// quietly: a frame that fails to draw must leave no pixels behind. A stale
// frame reads back cleanly and reports a value from a different minute,
// which looks exactly like a correct reading.

function fakeCanvas(pixels) {
  // pixels: (x, y) -> [r,g,b,a]. Records what was asked of it.
  const calls = { clearRect: 0, drawImage: 0, getImageData: 0 };
  const canvas = {
    width: 0,
    height: 0,
    calls,
    failContext: false,
    failDraw: false,
    failRead: false,
    getContext(id) {
      if (id !== '2d' || canvas.failContext) return null;
      return {
        clearRect: () => { calls.clearRect++; },
        drawImage: () => {
          calls.drawImage++;
          if (canvas.failDraw) throw new Error('the picture is closed');
        },
        getImageData: (x, y) => {
          calls.getImageData++;
          if (canvas.failRead) throw new Error('tainted canvas');
          return { data: pixels(x, y) ?? [0, 0, 0, 0] };
        }
      };
    }
  };
  return canvas;
}

const nothing = () => undefined;
const img = (width, height, readExact) => ({ image: {}, width, height, readExact });
const settle = async () => { for (let i = 0; i < 6; i++) await Promise.resolve(); };

export async function runTests(mod) {
  const { FrameSampler } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  (${detail})` : ''}`);
    if (!cond) failures.push(label);
  };
  const pix = (x, y) => [x % 256, y % 256, (x + y) % 256, 255];

  console.log('a held frame reads back:');
  {
    const c = fakeCanvas(pix);
    const s = new FrameSampler(nothing, () => c);
    check('nothing reads before a frame arrives', s.at(0, 0) === null);
    check('and it reports no size', s.size === null);
    check('a frame is taken', s.hold(img(700, 600)) === true);
    check('it reports that size',
      JSON.stringify(s.size) === '{"width":700,"height":600}');
    check('a pixel reads back',
      JSON.stringify(s.at(3, 4)) === '[3,4,7,255]',
      JSON.stringify(s.at(3, 4)));
    check('the canvas took its size', c.width === 700 && c.height === 600,
      `${c.width}x${c.height}`);
    check('the last pixel reads back', s.at(699, 599) !== null);
  }

  console.log('\noutside the frame reads nothing:');
  {
    const s = new FrameSampler(nothing, () => fakeCanvas(pix));
    s.hold(img(700, 600));
    check('one past the right edge', s.at(700, 0) === null);
    check('one past the bottom', s.at(0, 600) === null);
    check('a negative column', s.at(-1, 0) === null);
    check('a negative row', s.at(0, -1) === null);
    check('a fractional position', s.at(3.5, 4) === null);
    check('NaN', s.at(NaN, 4) === null);
  }

  console.log('\na frame that cannot be drawn leaves nothing behind:');
  {
    // The regression this file is for. A stale frame reads back cleanly and
    // reports a value from a different minute.
    const c = fakeCanvas(pix);
    const s = new FrameSampler(nothing, () => c);
    s.hold(img(700, 600));
    check('the good frame reads', s.at(10, 10) !== null);
    c.failDraw = true;
    s.hold(img(700, 600));
    check('nothing reads from the bad one', s.at(10, 10) === null,
      JSON.stringify(s.at(10, 10)));
    check('and no size is reported', s.size === null);
    check('and there is no frame to draw', s.frame === null);
  }

  console.log('\na missing or empty frame clears the last one:');
  {
    const s = new FrameSampler(nothing, () => fakeCanvas(pix));
    for (const [what, bad] of [['null', null], ['a zero-width frame', img(0, 600)],
      ['a zero-height frame', img(700, 0)], ['a frame of no known size', img(NaN, 600)]]) {
      s.hold(img(700, 600));
      check(`${what} clears it`, s.hold(bad) === false && s.at(10, 10) === null);
    }
  }

  console.log('\na canvas that refuses to be read reports nothing:');
  {
    const c = fakeCanvas(pix);
    const s = new FrameSampler(nothing, () => c);
    s.hold(img(700, 600));
    c.failRead = true;
    check('a tainted read is caught', s.at(10, 10) === null);
    const noCtx = fakeCanvas(pix);
    noCtx.failContext = true;
    const s2 = new FrameSampler(nothing, () => noCtx);
    s2.hold(img(700, 600));
    check('no 2d context means nothing reads', s2.at(0, 0) === null);
  }

  console.log('\na frame is drawn only when it is sampled, and once:');
  {
    // A loop plays with no cursor on the map most of the time, and drawing
    // takes the thread that has to paint the next frame.
    let made = 0;
    const c = fakeCanvas(pix);
    const s = new FrameSampler(nothing, () => { made++; return c; });
    for (let i = 0; i < 20; i++) s.hold(img(700, 600));
    check('twenty frames nobody sampled cost nothing',
      made === 0 && c.calls.drawImage === 0, `${made} ${c.calls.drawImage}`);
    for (let i = 0; i < 20; i++) {
      s.hold(img(700, 600));
      s.at(1, 1);
      s.at(2, 2);
    }
    check('one canvas serves every frame', made === 1, String(made));
    check('a sampled frame is drawn once', c.calls.drawImage === 20, String(c.calls.drawImage));
    check('...on a cleared canvas', c.calls.clearRect === 20, String(c.calls.clearRect));
  }

  console.log('\na frame of a new size resizes the canvas:');
  {
    const c = fakeCanvas(pix);
    const s = new FrameSampler(nothing, () => c);
    s.hold(img(700, 600));
    s.at(0, 0);
    s.hold(img(512, 512));
    check('the old far corner is now outside', s.at(699, 599) === null);
    check('the new corner reads', s.at(511, 511) !== null);
    check('the canvas followed', c.width === 512 && c.height === 512,
      `${c.width}x${c.height}`);
  }

  console.log('\nclear forgets the frame:');
  {
    const s = new FrameSampler(nothing, () => fakeCanvas(pix));
    s.hold(img(700, 600));
    s.clear();
    check('nothing reads', s.at(10, 10) === null);
    check('no size', s.size === null);
    check('a later frame works again',
      s.hold(img(700, 600)) === true && s.at(10, 10) !== null);
  }

  // A 2D canvas rounds a partly transparent pixel on the way out, so the
  // sampler asks for the file's own bytes. Stub readers stand in for WebGL;
  // whether WebGL returns the bytes unchanged was measured in three browser
  // engines (sampler.ts).
  const bytesOf = (w, h, fill) => {
    const out = new Uint8Array(w * h * 4);
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) out.set(fill(x, y), (y * w + x) * 4);
    }
    return out;
  };
  // The file's bytes for a frame: its edge pixels at alpha 128. The canvas
  // stub hands back the same pixels rounded, as a real canvas would.
  const edge = (x, y) => [x % 200, y % 200, 7, 128];
  const rounded = (x, y) => [(x % 200) + 1, y % 200, 7, 128];
  const exactly = () => Promise.resolve(bytesOf(40, 30, edge));

  console.log('\nan opaque pixel comes from the canvas, which keeps it exact:');
  {
    let reads = 0;
    const s = new FrameSampler(nothing, () => fakeCanvas(pix));
    s.hold(img(40, 30, () => { reads++; return exactly(); }));
    check('an opaque sample is the canvas pixel',
      s.at(12, 7)?.join() === pix(12, 7).join(), String(s.at(12, 7)));
    check('...counted exact', s.exact === true);
    check('...without reading the bytes', reads === 0, String(reads));
  }

  console.log('\na partly transparent pixel comes from the file\'s bytes once they are in:');
  {
    let reads = 0;
    let told = 0;
    const s = new FrameSampler(() => { told++; }, () => fakeCanvas(rounded));
    const frame = () => img(40, 30, () => { reads++; return exactly(); });
    s.hold(frame());
    check('until then the canvas answers',
      s.at(12, 7)?.join() === rounded(12, 7).join(), String(s.at(12, 7)));
    check('...and is not exact', s.exact === false);
    await settle();
    check('the reader is told to look again', told === 1, String(told));
    check('now it is the file\'s own', s.at(12, 7)?.join() === '12,7,7,128', String(s.at(12, 7)));
    check('...and says so', s.exact === true);
    s.at(3, 4);
    await settle();
    check('the bytes are read once per frame', reads === 1 && told === 1, `${reads} ${told}`);
    s.hold(frame());
    s.at(3, 4);
    await settle();
    check('a new frame reads its own', reads === 2, String(reads));
  }

  console.log('\nwithout the bytes the canvas answers, and says it is not exact:');
  {
    const ways = {
      'a read that gives nothing': () => Promise.resolve(null),
      'a read that fails': () => Promise.reject(new Error('no WebGL')),
      'bytes of the wrong size': () => Promise.resolve(new Uint8Array(12)),
      'a frame with no way to read it': undefined
    };
    for (const [what, read] of Object.entries(ways)) {
      let told = 0;
      const s = new FrameSampler(() => { told++; }, () => fakeCanvas(rounded));
      s.hold(img(40, 30, read));
      s.at(5, 6);
      await settle();
      check(what, s.at(5, 6)?.join() === rounded(5, 6).join() && s.exact === false && told === 0,
        `${s.at(5, 6)} ${told}`);
    }
    const empty = new FrameSampler(nothing, () => fakeCanvas(rounded));
    check('nothing sampled is not exact', empty.exact === false);
  }

  console.log('\nbytes that come after their frame is gone are dropped:');
  {
    let give = nothing;
    let told = 0;
    const s = new FrameSampler(() => { told++; }, () => fakeCanvas(rounded));
    s.hold(img(40, 30, () => new Promise((resolve) => { give = resolve; })));
    s.at(1, 1);
    s.hold(img(40, 30, () => Promise.resolve(null)));
    give(bytesOf(40, 30, edge));
    await settle();
    check('the next frame does not read the last one\'s bytes',
      s.at(12, 7)?.join() === rounded(12, 7).join() && s.exact === false && told === 0,
      String(s.at(12, 7)));
    s.hold(img(40, 30, exactly));
    s.at(1, 1);
    await settle();
    s.clear();
    check('clear drops them', s.at(12, 7) === null && s.exact === false);
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall sampler assertions passed');
  return failures.length ? 1 : 0;
}
