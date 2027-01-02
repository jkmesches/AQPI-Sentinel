// Playback stepping and the blank-frame skip.
//
// Run:  node validation_tests/js/run_map_playback.mjs
//
// Both failures available here animate convincingly. A skip rule with no
// stop condition spins the whole list without painting when every frame is
// blank, and the loop stops being something a reader can interrupt. Skipping
// against a stale or partial activity list jumps to the wrong frames, which
// reads as playback picking steps at random.

export function runTests(mod) {
  const {
    nextInterestingStep, remainingDwell, stepTo,
    normalizeSpeed, dwellFor, stepSpeed, speedLabel,
    ACTIVITY_FLOOR, MAX_SKIP_PER_TICK, FRAME_DWELL_MS, SPEEDS,
    DEFAULT_SPEED, MIN_DWELL_MS, MAX_DWELL_MS, LoadPace, readyAhead, steadyDwell
  } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const BLANK = 0.001;
  const BUSY = 0.08;
  // n frames, with the ones at `blanks` below the floor.
  const act = (n, blanks = []) =>
    Array.from({ length: n }, (_, i) => (blanks.includes(i) ? BLANK : BUSY));

  console.log('with no activity data it steps linearly:');
  {
    check('no data steps by one', nextInterestingStep(0, 10, []) === 1);
    check('...and wraps at the end', nextInterestingStep(9, 10, []) === 0);
    // A partial reading would skip against the wrong frames, so it is used
    // only when it covers the list exactly.
    check('a short list is ignored', nextInterestingStep(0, 10, act(5)) === 1);
    check('a long list is ignored',
      nextInterestingStep(0, 10, act(20, [1, 2, 3])) === 1);
    check('an empty step list stays at zero', nextInterestingStep(5, 0, []) === 0);
  }

  console.log('\nblank frames are skipped when the data covers them:');
  {
    check('one blank is passed over',
      nextInterestingStep(0, 10, act(10, [1])) === 2);
    check('a run of three is passed over',
      nextInterestingStep(0, 10, act(10, [1, 2, 3])) === 4);
    check('a busy next frame is not skipped',
      nextInterestingStep(0, 10, act(10, [5])) === 1);
    check('skipping wraps past the end',
      nextInterestingStep(7, 10, act(10, [8, 9])) === 0,
      String(nextInterestingStep(7, 10, act(10, [8, 9]))));
    check('exactly at the floor is not blank',
      nextInterestingStep(0, 5, [BUSY, ACTIVITY_FLOOR, BUSY, BUSY, BUSY]) === 1);
    check('just under the floor is blank',
      nextInterestingStep(0, 5,
        [BUSY, ACTIVITY_FLOOR - 1e-6, BUSY, BUSY, BUSY]) === 2);
  }

  console.log('\nthe skip is bounded, so a blank list still plays:');
  {
    // The regression this file exists for.
    const allBlank = Array.from({ length: 40 }, () => BLANK);
    const landed = nextInterestingStep(0, 40, allBlank);
    check('a wholly blank list still advances', landed !== 0, String(landed));
    check('...by exactly the skip bound plus one',
      landed === (1 + MAX_SKIP_PER_TICK) % 40, String(landed));
    check('the bound is six', MAX_SKIP_PER_TICK === 6, String(MAX_SKIP_PER_TICK));
    // Running the loop forward must cover the list rather than cycling a
    // few indices forever.
    let at = 0;
    const seen = new Set([0]);
    for (let k = 0; k < 200; k++) {
      at = nextInterestingStep(at, 40, allBlank);
      seen.add(at);
    }
    check('...and repeated ticks reach every frame', seen.size === 40,
      `${seen.size}/40`);
  }

  console.log('\nthe current frame is never skipped onto:');
  {
    // A single-frame list has nowhere else to go, and the `i !== from`
    // guard is what stops the scan there.
    check('one blank frame stays put', nextInterestingStep(0, 1, [BLANK]) === 0);
    check('one busy frame stays put', nextInterestingStep(0, 1, [BUSY]) === 0);
    // An all-blank list used to park. The scan walked the whole way round
    // and landed back on `from`, and returning that stopped playback with
    // the control still reading as playing and the time axis frozen.
    // Seven tilt frames on a clear day are exactly that shape, since the
    // skip bound is six. Fixed on 2026-11-21.
    const allBlank = (n) => Array.from({ length: n }, () => BLANK);
    for (const [from, n] of [[0, 2], [3, 7], [0, 7], [6, 7], [5, 6],
      [0, 3], [2, 4], [0, 12], [11, 12]]) {
      const got = nextInterestingStep(from, n, allBlank(n));
      check(`an all-blank list of ${n} advances from ${from}`,
        got !== from, `stayed on ${got}`);
      check(`...and ${got} is a real step`, got >= 0 && got < n, String(got));
    }
    check('an all-blank pair advances to the other frame',
      nextInterestingStep(0, 2, [BLANK, BLANK]) === 1,
      String(nextInterestingStep(0, 2, [BLANK, BLANK])));
    check('an all-blank seven advances by one',
      nextInterestingStep(3, 7, allBlank(7)) === 4,
      String(nextInterestingStep(3, 7, allBlank(7))));
    check('and wraps at the end',
      nextInterestingStep(6, 7, allBlank(7)) === 0,
      String(nextInterestingStep(6, 7, allBlank(7))));
    check('one busy frame among them is still what the scan finds',
      nextInterestingStep(0, 7,
        [BLANK, BLANK, BLANK, BUSY, BLANK, BLANK, BLANK]) === 3);
    // Playing an all-blank list has to keep moving, or the time axis
    // stops while the control says it is running. Walked here rather than
    // asserted at one position, since the old fault appeared only at a
    // particular length.
    for (const n of [2, 3, 5, 6, 7, 8, 13]) {
      const seen = new Set();
      let at = 0;
      for (let tick = 0; tick < n * 2; tick++) {
        at = nextInterestingStep(at, n, allBlank(n));
        seen.add(at);
      }
      check(`playing ${n} blank frames visits more than one`, seen.size > 1,
        `visited ${seen.size}`);
    }
  }

  console.log('\nthe dwell absorbs the time the frame took:');
  {
    check('a fast frame waits out the rest',
      remainingDwell(1000, 1200, 900) === 700, String(remainingDwell(1000, 1200, 900)));
    // With no floor, a frame that came late was replaced before the screen
    // had drawn it, and the loop seemed to skip.
    check('a frame that took the whole dwell still shows for the least time',
      remainingDwell(1000, 1900, 900) === MIN_DWELL_MS);
    const waits = [0, 1, 2, 3, 50].map((n) => mod.dwellAfter(n, 900)).join();
    check('one failed frame is passed over, and a server that is down is given time',
      waits === `900,${MIN_DWELL_MS},900,5000,5000`, waits);
    check('...and never less than the speed asks for', mod.dwellAfter(9, 8000) === 8000);
    check('so does one that took far longer',
      remainingDwell(1000, 5000, 900) === MIN_DWELL_MS, String(remainingDwell(1000, 5000, 900)));
    check('an instant frame waits the full dwell',
      remainingDwell(1000, 1000, 900) === 900);
    check('the default dwell is 900 ms', FRAME_DWELL_MS === 900,
      String(FRAME_DWELL_MS));
    check('...and is used when none is given',
      remainingDwell(0, 0) === FRAME_DWELL_MS);
  }

  console.log('\na loop that is still downloading slows down instead of stopping:');
  {
    check('a loaded loop plays at its speed', steadyDwell(225, 30, 0, 500) === 225);
    check('so does one whose pace is not known', steadyDwell(225, 2, 20, null) === 225);
    check('frames that come faster than they play change nothing',
      steadyDwell(900, 4, 26, 300) === 900);
    // 4 ready and 26 to come at 500 ms each: 13 s of download over 30 frames.
    const d = steadyDwell(225, 4, 26, 500);
    check('the download is spread over every frame', Math.abs(d - 13000 / 30) < 1e-9, String(d));
    check('nothing ready plays at the network\'s pace', steadyDwell(225, 0, 30, 500) === 500);
    check('a stuck network has a limit', steadyDwell(225, 0, 30, 1e9) === MAX_DWELL_MS);
    for (const bad of [NaN, 0, -5]) {
      check(`a pace of ${bad} is ignored`, steadyDwell(225, 0, 30, bad) === 225);
    }
    // Played out: the frame due never arrives after its turn.
    let clock = 0;
    let late = 0;
    for (let shown = 4; shown < 30; shown++) {
      const done = (k) => (k - 3) * 500;
      const have = Math.min(30, 4 + Math.floor(clock / 500));
      clock += steadyDwell(225, Math.max(0, have - shown), 30 - have, 500);
      if (done(shown) > clock + 500) late++;
    }
    check('no frame is more than one download late', late === 0, String(late));
  }

  console.log('\nthe pace is measured over the last few seconds:');
  {
    const p = new LoadPace();
    check('nothing is known at first', p.msPerFrame === null);
    p.note(3, 0);
    p.note(4, 400);
    check('one frame is not a pace', p.msPerFrame === null);
    p.note(5, 1000);
    check('two are', p.msPerFrame === 500, String(p.msPerFrame));
    for (let t = 2000; t <= 20000; t += 1000) p.note(5 + t / 1000, t);
    check('old samples are dropped', p.msPerFrame === 1000, String(p.msPerFrame));
    p.note(0, 21000);
    check('another loop starts it over', p.msPerFrame === null);
  }

  console.log('\nthe lead counts what can play without a wait:');
  {
    check('up to the first gap', readyAhead(1, [true, true, true, false, true]) === 1);
    check('round the end of the loop', readyAhead(3, [true, true, false, true, true]) === 3);
    check('a full loop counts all but the frame shown', readyAhead(2, [true, true, true]) === 2);
    check('an empty list has none', readyAhead(0, []) === 0);
  }

  console.log('\nthe step buttons wrap:');
  {
    check('first goes to zero', stepTo(5, 10, 'first') === 0);
    check('last goes to the end', stepTo(5, 10, 'last') === 9);
    check('next advances', stepTo(5, 10, 'next') === 6);
    check('prev retreats', stepTo(5, 10, 'prev') === 4);
    check('next wraps at the end', stepTo(9, 10, 'next') === 0);
    // Without the + total, this is -1, which reads as "no step".
    check('prev wraps at the start', stepTo(0, 10, 'prev') === 9,
      String(stepTo(0, 10, 'prev')));
    check('an empty list has no step', stepTo(0, 0, 'next') === -1);
    check('...whichever button', stepTo(0, 0, 'first') === -1
      && stepTo(0, 0, 'last') === -1 && stepTo(0, 0, 'prev') === -1);
    check('a single step stays put',
      stepTo(0, 1, 'next') === 0 && stepTo(0, 1, 'prev') === 0);
  }

  // The speed arrives from stored preferences and from a link, so it can be
  // a string, a zero, a negative or a NaN. Each of those turned straight
  // into a dwell is either a loop that spins or one that never ticks.
  console.log('\nthe speed control cannot produce a bad dwell:');
  {
    check('1x is the plain dwell', dwellFor(1) === FRAME_DWELL_MS);
    check('2x halves it', dwellFor(2) === FRAME_DWELL_MS / 2);
    check('a half speed doubles it', dwellFor(0.5) === FRAME_DWELL_MS * 2);
    check('every offered speed clears the floor',
      SPEEDS.every((s) => dwellFor(s) >= MIN_DWELL_MS));
    check('the default is one of them', SPEEDS.includes(DEFAULT_SPEED));
    const name = (v) => (v === '' ? "''" : String(v));
    for (const bad of [0, -2, NaN, Infinity, null, undefined, {}, [],
      'fast', '', 3, 1000]) {
      const got = normalizeSpeed(bad);
      check(`${name(bad)} falls back to the default`,
        got === DEFAULT_SPEED, String(got));
      check(`...and ${name(bad)} still gives a usable dwell`,
        dwellFor(bad) >= MIN_DWELL_MS && Number.isFinite(dwellFor(bad)),
        String(dwellFor(bad)));
    }
    check('a numeric string is honored, since a link carries strings',
      normalizeSpeed('2') === 2);
    check('a dwell is never below the floor',
      dwellFor(1e9) >= MIN_DWELL_MS, String(dwellFor(1e9)));
  }

  console.log('\nstepping the speed clamps rather than wrapping:');
  {
    check('faster from 1x', stepSpeed(1, 1) === 2);
    check('slower from 1x', stepSpeed(1, -1) === 0.5);
    check('the fastest stays put', stepSpeed(SPEEDS[SPEEDS.length - 1], 1)
      === SPEEDS[SPEEDS.length - 1]);
    check('the slowest stays put', stepSpeed(SPEEDS[0], -1) === SPEEDS[0]);
    check('a step of zero changes nothing', stepSpeed(2, 0) === 2);
    check('two notches skips one', stepSpeed(0.5, 2) === SPEEDS[2]);
    check('a step past the end clamps there', stepSpeed(1, 99)
      === SPEEDS[SPEEDS.length - 1]);
    check('a step past the start clamps there',
      stepSpeed(4, -99) === SPEEDS[0]);
    check('a NaN step changes nothing', stepSpeed(2, NaN) === 2);
    check('stepping a bad speed starts from the default',
      stepSpeed('nonsense', 1) === stepSpeed(DEFAULT_SPEED, 1));
    check('a whole speed reads without a decimal', speedLabel(2) === '2x');
    check('a fractional one keeps one place', speedLabel(0.5) === '0.5x');
    check('every offered speed has a label',
      SPEEDS.every((s) => /^\d+(\.\d)?x$/.test(speedLabel(s))),
      SPEEDS.map(speedLabel).join(' '));
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall playback assertions passed');
  return failures.length ? 1 : 0;
}
