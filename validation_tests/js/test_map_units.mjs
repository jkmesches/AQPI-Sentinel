// Which units a product offers, and which of them are current.
//
// Run:  node validation_tests/js/run_map_units.mjs
//
// The hazard here is requesting images nobody writes any more. Three of
// AQPI's six multi-unit products stopped publishing millimeters on
// 2026-09-30, and the old images are still served, so asking for "mm" there
// hands the reader rainfall months old looking exactly like this hour's.
// Those three are converted from the inch images instead.
//
// TABLE is what backend/config.py produces for the aqpi profile. STALE is
// the table a backend from before the conversion sends, and the shape any
// subtree that stops later will have.

const TABLE = {
  qpe_15min: {
    units: ['in', 'mm'],
    state: { in: 'live', mm: 'converted:in' }
  },
  qpe_1hr: {
    units: ['in', 'mm'],
    state: { in: 'live', mm: 'converted:in' }
  },
  precip_rate_radar: {
    units: ['in/h', 'mm/h'],
    state: { 'in/h': 'live', 'mm/h': 'converted:in/h' }
  },
  fcst_total_precip: {
    units: ['in', 'mm'],
    state: { in: 'live', mm: 'live' }
  },
  fcst_precip_rate: {
    units: ['in/h', 'mm/h'],
    state: { 'in/h': 'live', 'mm/h': 'live' }
  }
};

const STALE = {
  qpe_1hr: {
    units: ['in', 'mm'],
    state: { in: 'live', mm: 'stale:2026-09-30' }
  }
};

export function runTests(mod) {
  const {
    unitChoices, defaultUnit, imageUnit, unitNote, unitTitle, resolveUnit
  } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  console.log('a product offers the units it publishes:');
  {
    const q = unitChoices(TABLE, 'qpe_1hr').map((c) => c.key);
    check('qpe_1hr offers in and mm', q.join(',') === 'in,mm', q.join(','));
    const r = unitChoices(TABLE, 'precip_rate_radar').map((c) => c.key);
    check('a rate product offers the rate labels',
      r.join(',') === 'in/h,mm/h', r.join(','));
    check('the canonical unit comes first',
      unitChoices(TABLE, 'qpe_1hr')[0].key === 'in');
  }

  console.log('\na product with no choice offers no control:');
  {
    // A single-option toggle suggests there is something to pick.
    check('an unknown product', unitChoices(TABLE, 'comp_ref').length === 0);
    check('a null table', unitChoices(null, 'qpe_1hr').length === 0);
    check('an empty table', unitChoices({}, 'qpe_1hr').length === 0);
    check('a one-unit entry',
      unitChoices({ x: { units: ['in'], state: { in: 'live' } } }, 'x')
        .length === 0);
    check('an entry with no units',
      unitChoices({ x: { units: [], state: {} } }, 'x').length === 0);
  }

  console.log('\nthe images requested are the current ones:');
  {
    for (const [pid, unit, want] of [
      ['qpe_15min', 'mm', 'in'], ['qpe_1hr', 'mm', 'in'],
      ['precip_rate_radar', 'mm/h', 'in/h'],
      ['qpe_1hr', 'in', 'in'], ['precip_rate_radar', 'in/h', 'in/h'],
      ['fcst_total_precip', 'mm', 'mm'], ['fcst_precip_rate', 'mm/h', 'mm/h']
    ]) {
      const got = imageUnit(unitChoices(TABLE, pid), unit);
      check(`${pid} in ${unit} asks for ${want}`, got === want, String(got));
    }
    check('no unit asks for the canonical images',
      imageUnit(unitChoices(TABLE, 'qpe_1hr'), null) === null);
    check('a product with no units asks for none',
      imageUnit([], 'mm') === null);
    check('a unit left over from another product asks for none',
      imageUnit(unitChoices(TABLE, 'qpe_1hr'), 'mm/h') === null);
    check('a stale unit still asks for its own images',
      imageUnit(unitChoices(STALE, 'qpe_1hr'), 'mm') === 'mm');
  }

  console.log('\na converted unit is as current as its source:');
  {
    for (const pid of Object.keys(TABLE)) {
      const c = unitChoices(TABLE, pid);
      check(`${pid}: both units are live and neither warns`,
        c.every((u) => u.live && u.since === null
          && unitNote(c, u.key) === null));
    }
    const old = unitChoices({ x: { units: ['in', 'mm'],
      state: { in: 'stale:2026-12-01', mm: 'converted:in' } } }, 'x');
    check('a stale source makes the converted unit stale too',
      unitNote(old, 'mm') === 'not published since 2026-12-01',
      String(unitNote(old, 'mm')));
    const lost = unitChoices({ x: { units: ['in', 'mm'],
      state: { in: 'live', mm: 'converted:cm' } } }, 'x');
    check('a source the product does not have is not live',
      lost[1].live === false && lost[1].from === null);
    check('and is never requested', imageUnit(lost, 'mm') !== 'cm');
  }

  console.log('\nthe button says where the numbers come from:');
  {
    const title = (t, pid, i) => unitTitle(unitChoices(t, pid)[i]);
    check('converted', title(TABLE, 'qpe_1hr', 1)
      === 'mm: converted from the current in images',
      title(TABLE, 'qpe_1hr', 1));
    check('published', title(TABLE, 'fcst_total_precip', 1)
      === 'mm: published and current', title(TABLE, 'fcst_total_precip', 1));
    check('stale', title(STALE, 'qpe_1hr', 1)
      === 'mm: not published since 2026-09-30', title(STALE, 'qpe_1hr', 1));
  }

  console.log('\na stale unit is the one the backend said:');
  {
    // A state that stops travelling with the choice turns every unit into
    // one that looks current.
    const mm = unitChoices(STALE, 'qpe_1hr')[1];
    check('it is not live', mm.live === false);
    check('a stale unit carries the date it stopped',
      mm.since === '2026-09-30', String(mm.since));
    check('a live unit carries no date',
      unitChoices(TABLE, 'fcst_total_precip')[1].since === null);
  }

  console.log('\nan unrecorded state is treated as not live:');
  {
    // A unit nobody checked is not a unit anybody can vouch for.
    const t = { x: { units: ['in', 'mm'], state: { in: 'live' } } };
    const mm = unitChoices(t, 'x')[1];
    check('it is not live', mm.live === false);
    check('and it has no date to show', mm.since === null);
    check('so it still warns', unitNote(unitChoices(t, 'x'), 'mm')
      === 'not published', String(unitNote(unitChoices(t, 'x'), 'mm')));
  }

  console.log('\nthe default is the canonical unit:');
  {
    // The L1 thresholds were characterized against it, so defaulting
    // elsewhere would move what the checks measure.
    for (const pid of Object.keys(TABLE)) {
      check(`${pid} defaults to ${TABLE[pid].units[0]}`,
        defaultUnit(unitChoices(TABLE, pid)) === TABLE[pid].units[0]);
    }
    check('no choices means no unit on the request',
      defaultUnit([]) === null);
    check('and an unknown product sends none',
      defaultUnit(unitChoices(TABLE, 'comp_ref')) === null);
  }

  console.log('\nthe warning appears only where it should:');
  {
    const q = unitChoices(STALE, 'qpe_1hr');
    check('the live unit says nothing', unitNote(q, 'in') === null);
    check('the stale one names the date',
      unitNote(q, 'mm') === 'not published since 2026-09-30',
      String(unitNote(q, 'mm')));
    check('a null unit says nothing', unitNote(q, null) === null);
    check('a unit the product does not have says nothing',
      unitNote(q, 'mm/h') === null);
    const f = unitChoices(TABLE, 'fcst_total_precip');
    check('a product whose units are both live says nothing',
      unitNote(f, 'in') === null && unitNote(f, 'mm') === null);
  }

  console.log('\na unit does not survive a change of product:');
  {
    // Carrying "mm/h" to a product whose units are "in" and "mm" sends a
    // label the backend answers 400 to.
    const depth = unitChoices(TABLE, 'qpe_1hr');
    const rate = unitChoices(TABLE, 'precip_rate_radar');
    check('a rate unit on a depth product falls back',
      resolveUnit(depth, 'mm/h') === 'in', String(resolveUnit(depth, 'mm/h')));
    check('a depth unit on a rate product falls back',
      resolveUnit(rate, 'mm') === 'in/h', String(resolveUnit(rate, 'mm')));
    check('a unit the product does have is kept',
      resolveUnit(depth, 'mm') === 'mm');
    check('null takes the default', resolveUnit(depth, null) === 'in');
    check('a product with no units takes none',
      resolveUnit([], 'mm') === null);
    check('an invented unit falls back',
      resolveUnit(depth, 'furlongs') === 'in');
  }

  console.log(failures.length
    ? `\n${failures.length} FAILED: ${failures.join(', ')}`
    : '\nall unit assertions passed');
  return failures.length ? 1 : 0;
}
