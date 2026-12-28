// Millimeters read off an inch image.
//
// Run:  node validation_tests/js/run_map_ramp_convert.mjs
//
// The same pixel must read as the same amount of rain in either unit. The
// published millimeter bar is the inch bar times 25, so a conversion copied
// from that bar would be 1.6% low, and these assertions hold it to 25.4.

const RAIN = [
  ['qpe_15min', 'in', 'mm'],
  ['qpe_1hr', 'in', 'mm'],
  ['precip_rate_radar', 'in/h', 'mm/h']
];

/** Whether two numbers agree to float rounding. */
const near = (a, b) => Math.abs(a - b) <= 1e-9 * Math.max(1, Math.abs(b));

/** A repeatable stream of colors, some on a stop, some near one, some not. */
function* pixels(ramp, count) {
  let seed = 20261228;
  const next = (n) => {
    seed = (Math.imul(seed, 1103515245) + 12345) >>> 0;
    return Math.floor((seed / 2 ** 32) * n);
  };
  for (let i = 0; i < count; i++) {
    const hex = ramp.stops[next(ramp.stops.length)].color;
    const jitter = [0, 3, 40][i % 3];
    const rgb = [1, 3, 5].map((at) => {
      const c = parseInt(hex.slice(at, at + 2), 16) + next(2 * jitter + 1) - jitter;
      return Math.min(255, Math.max(0, c));
    });
    yield { rgb, alpha: i % 4 === 0 ? 1 + next(255) : 255 };
  }
}

function checkPixels(mod, check, painted, shown, name) {
  let read = 0;
  let wrong = 0;
  for (const { rgb, alpha } of pixels(painted, 6000)) {
    const a = mod.invert(painted, rgb, alpha, { exact: true });
    const b = mod.invert(shown, rgb, alpha, { exact: true });
    if ((a === null) !== (b === null)) { wrong++; continue; }
    if (a === null) continue;
    read++;
    if (!near(b.value, a.value * 25.4) || !near(b.lo, a.lo * 25.4)
      || !near(b.hi, a.hi * 25.4)) wrong++;
  }
  check(`${name}: a pixel reads the same rain in both units`,
    wrong === 0 && read > 2000, `${read} read, ${wrong} wrong`);
}

function checkLegend(mod, check, painted, shown, name, unit) {
  check(`${name}: the scale runs 0.254 to 508`,
    near(shown.min, 0.254) && near(shown.max, 508), `${shown.min} ${shown.max}`);
  check(`${name}: the title names ${unit}`,
    shown.label.endsWith(`[${unit}]`) && shown.unit === unit, shown.label);
  check(`${name}: an inch and 25.4 mm sit at the same place`,
    near(mod.fractionFor(shown, 25.4), mod.fractionFor(painted, 1)));
  for (const width of [182, 300, 420]) {
    const { ticks } = mod.barLayout(shown, width, 7.2, 1);
    const ok = ticks.every((t) => near(t.at, mod.fractionFor(painted, t.value / 25.4)));
    check(`${name}: ticks at ${width} px sit where their rain is`,
      ok && ticks.length > 2, ticks.map((t) => t.label).join(' '));
    // Most rain sits in the lower decades, so a bar marked only near its
    // top can't be read.
    for (const ramp of [painted, shown]) {
      const low = mod.barLayout(ramp, width, 7.2, 1).ticks
        .filter((t) => t.at > 0 && t.at < 0.6);
      check(`${name}: the ${ramp.unit} bar at ${width} px marks its lower part`,
        low.length > 0 && low.every((t) => Number(t.label) > 0),
        low.map((t) => t.label).join(' '));
    }
  }
}

export function runTests(mod) {
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  (${detail})` : ''}`);
    if (!cond) failures.push(label);
  };

  for (const [product, from, to] of RAIN) {
    const painted = mod.rampForProduct(product, from);
    const before = JSON.stringify(painted);
    const shown = mod.rampInUnit(painted, to);
    check(`${product}: converts to ${to}`, shown !== null);
    if (!shown) continue;
    check(`${product}: every color stays`,
      shown.stops.every((s, i) => s.color === painted.stops[i].color));
    checkPixels(mod, check, painted, shown, product);
    checkLegend(mod, check, painted, shown, product, to);
    check(`${product}: the inch table is untouched`,
      JSON.stringify(painted) === before);
    check(`${product}: asking twice gives the same table`,
      mod.rampInUnit(painted, to) === shown);
  }

  console.log('\nthe hover text:');
  {
    const inches = mod.rampForProduct('qpe_1hr', 'in');
    const mm = mod.rampInUnit(inches, 'mm');
    const text = (ramp, value) => mod.readoutText(ramp,
      { value, lo: value, hi: value, distance: 0 });
    check('2 in prints as 50.8 mm',
      text(inches, 2) === '2.00 in' && text(mm, 2 * 25.4) === '50.8 mm',
      `${text(inches, 2)}, ${text(mm, 2 * 25.4)}`);
  }

  console.log('\na banded scale converts its limits and printed ticks:');
  {
    const inches = mod.RAMPS['aqpi-product-forecast-accum-in'];
    const mm = mod.rampInUnit(inches, 'mm');
    check('limits', mm.stops.every((s, i) => near(s.lo, inches.stops[i].lo * 25.4)
      && near(s.hi, inches.stops[i].hi * 25.4)));
    check('ticks', mm.ticks.every((t, i) => near(t.value, inches.ticks[i].value * 25.4)
      && t.fraction === inches.ticks[i].fraction));
    check('an open top band stays open', mm.stops.at(-1).open === 'above');
  }

  console.log('\na conversion nobody defined gives no table:');
  {
    const inches = mod.rampForProduct('qpe_1hr', 'in');
    check('inches to a rate', mod.rampInUnit(inches, 'mm/h') === null);
    check('dBZ to mm', mod.rampInUnit(mod.rampForProduct('comp_ref'), 'mm') === null);
    check('a unit named like an object method',
      mod.rampInUnit(inches, 'toString') === null);
    check('the same unit gives the table back',
      mod.rampInUnit(inches, 'in') === inches);
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall conversion assertions passed');
  return failures.length ? 1 : 0;
}
