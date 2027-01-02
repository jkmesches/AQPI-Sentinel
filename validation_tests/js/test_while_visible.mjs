// A timer that rests while the tab is hidden, and leaves nothing behind.
//
// Run:  node validation_tests/js/run_while_visible.mjs

import { mock } from 'node:test';

export function runTests(mod) {
  const { whileVisible } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const page = {
    hidden: false,
    listeners: new Set(),
    addEventListener(type, fn) { if (type === 'visibilitychange') this.listeners.add(fn); },
    removeEventListener(type, fn) { if (type === 'visibilitychange') this.listeners.delete(fn); },
    turn(hidden) { this.hidden = hidden; for (const fn of this.listeners) fn(); }
  };

  mock.timers.enable({ apis: ['setInterval'] });
  let ticks = 0;
  const stop = whileVisible(() => { ticks += 1; }, 1000, page);
  check('it does not call at once', ticks === 0);
  mock.timers.tick(999);
  check('...nor before the interval', ticks === 0);
  mock.timers.tick(1);
  check('it calls at the interval', ticks === 1, String(ticks));
  mock.timers.tick(3000);
  check('...again and again', ticks === 4, String(ticks));
  page.turn(true);
  mock.timers.tick(10_000);
  check('a hidden tab rests', ticks === 4, String(ticks));
  page.turn(false);
  check('a tab that comes back is called at once', ticks === 5, String(ticks));
  stop();
  page.turn(false);
  mock.timers.tick(10_000);
  check('stopped, it never calls again', ticks === 5, String(ticks));
  check('...and no listener is left', page.listeners.size === 0);
  mock.timers.reset();

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall while-visible assertions passed');
  return failures.length ? 1 : 0;
}
