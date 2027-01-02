// The flow classes of the stream gauges: their words, their colors, and their second cue.
//
// Run:  node validation_tests/js/run_map_flow_class.mjs

// Machado, Oliveira, and Fernandes (2009), severity 1.0, on linear RGB.
const VISION = {
  normal: [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
  protanopia: [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216],
    [-0.003882, -0.048116, 1.051998]],
  deuteranopia: [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413],
    [-0.011820, 0.042940, 0.968881]],
  tritanopia: [[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602],
    [0.004733, 0.691367, 0.303900]]
};

const linear = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
  .map((c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));

/** A color in OKLab, as one kind of vision sees it. */
function oklab(hex, vision) {
  const rgb = linear(hex);
  const [r, g, b] = VISION[vision].map((row) =>
    Math.min(1, Math.max(0, row.reduce((sum, k, i) => sum + k * rgb[i], 0))));
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s];
}

const apart = (a, b) => Math.min(...Object.keys(VISION).map((v) => {
  const [x, y] = [oklab(a, v), oklab(b, v)];
  return 100 * Math.hypot(...x.map((c, i) => c - y[i]));
}));

const luminance = (hex) => linear(hex)
  .reduce((sum, c, i) => sum + c * [0.2126, 0.7152, 0.0722][i], 0);
const contrast = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

export function runTests(mod) {
  const { FLOW_CLASSES, dotEdge, flowClassOf, isCurrent, ordinal, rankText } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  console.log('the classes are the five the backend sends, in order:');
  check('from least water to most',
    FLOW_CLASSES.map((c) => c.id).join() === 'much_below,below,normal,above,much_above');
  check('each is found by its name', FLOW_CLASSES.every((c) => flowClassOf(c.id) === c));
  check('no name, an empty one, and an unknown one give none',
    [undefined, '', 'flood', 'toString'].every((id) => flowClassOf(id) === undefined));

  console.log('\nthe colors stay apart for color blindness:');
  for (let i = 1; i < FLOW_CLASSES.length; i++) {
    const [a, b] = [FLOW_CLASSES[i - 1], FLOW_CLASSES[i]];
    const d = apart(a.color, b.color);
    check(`${a.name} and ${b.name}`, d >= 17, d.toFixed(1));
  }
  const far = apart(FLOW_CLASSES[0].color, FLOW_CLASSES[4].color);
  check('the two ends', far >= 25, far.toFixed(1));

  console.log('\nthe outer classes have a cue besides color:');
  check('only they have a ring',
    FLOW_CLASSES.map((c) => (c.ring ? 'o' : '.')).join('') === 'o...o');
  check('a dot never shrinks as the water rises',
    FLOW_CLASSES.every((c, i) => i === 0 || c.radius >= FLOW_CLASSES[i - 1].radius));
  check('the highest class is the largest',
    FLOW_CLASSES.every((c, i) => i === 4 || c.radius < FLOW_CLASSES[4].radius));
  for (const [theme, land] of [['dark', '#333333'], ['light', '#e9dfca']]) {
    const edges = FLOW_CLASSES.map((c) => dotEdge(c, theme));
    check(`the rings are heavier than the outlines in ${theme}`,
      edges[0].width >= 2 * edges[1].width && edges[4].width >= 2 * edges[3].width);
    check(`a dot stands off the ${theme} map, by its fill or its edge`,
      FLOW_CLASSES.every((c, i) => Math.max(contrast(c.color, land),
        contrast(edges[i].color, land)) >= 3));
  }

  console.log('\nthe percentile in words:');
  const text = (percentile, percentile_bound = '', flow_day = '01-01') =>
    rankText({ flow_class: 'normal', percentile, percentile_bound, flow_day });
  check('a day and an ordinal', text(92) === '92nd percentile for January 1', text(92));
  check('above the published ones',
    text(95, 'above') === 'above the 95th percentile for January 1');
  check('below the published ones',
    text(5, 'below') === 'below the 5th percentile for January 1');
  check('December 31', text(50, '', '12-31') === '50th percentile for December 31');
  check('February 29', text(50, '', '02-29') === '50th percentile for February 29');
  for (const [n, want] of [[1, '1st'], [2, '2nd'], [3, '3rd'], [4, '4th'], [11, '11th'],
    [12, '12th'], [13, '13th'], [21, '21st'], [22, '22nd'], [30, '30th'], [63, '63rd']]) {
    check(`${n} is ${want}`, ordinal(n) === want, ordinal(n));
  }
  check('a day that is no day says nothing',
    ['', '13-01', '00-10', '02-30', '01-00', '1-1', '<b>', undefined].every((d) => rankText(
      { percentile: 5, flow_day: d }) === ''));
  check('a percentile that is no whole number from 0 to 100 says nothing',
    [undefined, NaN, 5.5, null, '5', -5, 101, 150, 1e21].every((p) => rankText(
      { percentile: p, flow_day: '01-01' }) === ''));
  const tidal = rankText({ percentile: 78, flow_day: '01-01', flow_mean_m3s: 1337.5 });
  check('a tidal gauge says that its mean was ranked',
    tidal === '78th percentile for January 1 (24-hour mean)', tidal);
  check('an unknown side is left out',!text(5, '<b>').includes('<'));
  check('a gauge the backend did not rank says nothing', rankText({}) === '');

  console.log('\na list holds for an hour:');
  const HOUR = 3600000;
  check('to the hour', isCurrent(0, HOUR) && !isCurrent(0, HOUR + 1));
  check('a clock that was set back makes it old', !isCurrent(5 * HOUR, 0));
  check('a time that is missing does too', !isCurrent(NaN, 0) && !isCurrent(undefined, 0));

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall flow-class assertions passed');
  return failures.length ? 1 : 0;
}
