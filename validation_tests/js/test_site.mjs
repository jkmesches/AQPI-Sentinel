// Where the map opens, and which regional overlays it offers.
//
// The map is CONSTRUCTED from this result, so every failure path has to
// degrade to a usable camera rather than to undefined. And the empty-overlay
// case has to survive, because that is a profile saying "I have no Bay Area
// datasets" rather than a missing field — conflating the two is what puts
// Northern California watersheds on a map of Pasadena.

const BAY = { center: [-122.6, 37.95], zoom: 7.2 };
const FLOW = { center: [-118.17081, 34.2048], zoom: 9.5 };

const reply = (body, ok = true) => async () => ({ ok, json: async () => body });
const boom = async () => { throw new Error('network down'); };

export function runTests(mod) {
  const { resolveHomeView, ALL_OVERLAYS } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };
  const run = (body, ok) => resolveHomeView(BAY, reply(body, ok));

  return (async () => {
    console.log('a profile that supplies a home view is honoured:');
    {
      const r = await run({ home_view: FLOW, map_overlays: [] });
      check('centre is the profile\'s', r.home.center[0] === FLOW.center[0]
        && r.home.center[1] === FLOW.center[1], JSON.stringify(r.home.center));
      check('zoom is the profile\'s', r.home.zoom === 9.5, String(r.home.zoom));
      check('an EMPTY overlay list is honoured, not treated as missing',
        r.overlays.length === 0, JSON.stringify(r.overlays));
    }

    console.log('\nAQPI (no home_view in the payload) keeps its tuned view:');
    {
      const r = await run({ version: '0.6.0', map_overlays: [...ALL_OVERLAYS] });
      check('falls back to the Bay Area centre', r.home.center[0] === -122.6);
      check('and its zoom', r.home.zoom === 7.2);
      check('with every overlay offered', r.overlays.length === ALL_OVERLAYS.length,
        JSON.stringify(r.overlays));
    }
    {
      // An older backend predating the field must not lose its overlays.
      const r = await run({ version: '0.5.6' });
      check('a payload with NO map_overlays key keeps them all',
        r.overlays.length === ALL_OVERLAYS.length, JSON.stringify(r.overlays));
    }

    console.log('\nevery failure path still yields a usable camera:');
    for (const [label, body, ok] of [
      ['HTTP 500', {}, false],
      ['null home_view', { home_view: null }, true],
      ['home_view not an object', { home_view: 7 }, true],
      ['centre missing', { home_view: { zoom: 9 } }, true],
      ['centre too short', { home_view: { center: [1], zoom: 9 } }, true],
      ['zoom missing', { home_view: { center: [-118, 34] } }, true],
      ['zoom out of range', { home_view: { center: [-118, 34], zoom: 99 } }, true],
      ['NaN in centre', { home_view: { center: [NaN, 34], zoom: 9 } }, true],
    ]) {
      const r = await run(body, ok);
      check(`${label} -> fallback`, r.home.center[0] === -122.6 && r.home.zoom === 7.2,
        JSON.stringify(r.home));
    }
    {
      const r = await resolveHomeView(BAY, boom);
      check('a thrown fetch -> fallback',
        r.home.zoom === 7.2 && r.overlays.length === ALL_OVERLAYS.length);
    }

    console.log('\na lat/lon swap is rejected rather than opening mid-ocean:');
    {
      // [34.2, -118.17] instead of [-118.17, 34.2]: latitude -118 is not a
      // place, and MapLibre would silently clamp rather than complain.
      const r = await run({ home_view: { center: [34.2048, -118.17081], zoom: 9.5 } });
      check('swapped pair falls back', r.home.center[0] === -122.6,
        JSON.stringify(r.home.center));
    }
    {
      const r = await run({ home_view: { center: [-118.17081, 34.2048], zoom: 9.5 } });
      check('...while the correct order is accepted', r.home.center[1] === 34.2048);
    }

    console.log('\ncomposite extents are PER PRODUCT, not one box per site:');
    {
      // XQPI's real case: composite_ref sits on a sourced UTM grid while the
      // three QPE families render at a different aspect entirely, so applying
      // one box to all four would place three of them from a fourth's
      // geometry.
      const GOOD = { west: -119.564, east: -117.0, south: 33.2877, north: 35.0267 };
      const r = await run({ comp_extent: { composite_ref: GOOD }, comp_extent_provisional: [] });
      check('the named product gets its box', r.compExtent?.composite_ref?.west === -119.564,
        JSON.stringify(r.compExtent));
      check('a product with no entry has none', !r.compExtent?.qpe_15min);
      check('nothing is flagged provisional', r.compExtentProvisional.length === 0);
    }
    {
      const r = await run({
        comp_extent: { a: { west: -1, east: 1, south: -1, north: 1 },
                       b: { west: 1, east: -1, south: -1, north: 1 } },
        comp_extent_provisional: ['a']
      });
      // One bad entry must cost that product its overlay, not the whole table.
      check('a malformed entry is dropped', !r.compExtent?.b, JSON.stringify(r.compExtent));
      check('...while its valid siblings survive', !!r.compExtent?.a);
      check('provisional is a list of product ids',
        r.compExtentProvisional.length === 1 && r.compExtentProvisional[0] === 'a',
        JSON.stringify(r.compExtentProvisional));
    }
    {
      const r = await run({ version: '0.6.1' });
      check('no extents -> null, so the frontend keeps its own table',
        r.compExtent === null);
    }
    for (const [label, ext] of [
      ['an array',       [1, 2]],
      ['a string',       'everywhere'],
      ['all entries bad', { a: { west: 1, east: 1, south: 1, north: 1 } }],
    ]) {
      const r = await run({ comp_extent: ext });
      check(`${label} -> null`, r.compExtent === null, JSON.stringify(r.compExtent));
    }

    console.log('\nthe deployment identifies itself:');
    {
      const r = await run({ site_name: 'XQPI Sentinel', data_source: 'Archive',
                            has_radarca: false,
                            composite_product: 'composite_ref',
                            products: [{ id: 'composite_ref', label: 'Reflectivity' },
                                       { id: 'junk' }] });
      check('name', r.name === 'XQPI Sentinel', r.name);
      check('data source', r.dataSource === 'Archive', r.dataSource);
      check('has_radarca false is honoured', r.hasRadarca === false);
      check('an older backend without radarca offers no tilts', r.hasRadarDisplay === false);
      const off = await run({ has_radarca: false, has_radar_display: true });
      check('the tilts stay where only radarca is turned off',
        off.hasRadarca === false && off.hasRadarDisplay === true);
      check('malformed product entries are dropped',
        r.products?.length === 1 && r.products[0].id === 'composite_ref',
        JSON.stringify(r.products));
      check('the composite product id is carried through',
        r.compositeProduct === 'composite_ref', r.compositeProduct);
    }
    {
      const r = await run({ version: '0.6.1' });
      check('an older payload keeps the AQPI name', r.name === 'AQPI Sentinel',
        r.name);
      // The name is cosmetic and a wrong one is obvious. The source line is a
      // claim about where the bytes came from, and the old fallback made it on
      // every deployment: AQPI reads almost everything off its mount, and XQPI
      // never contacts radarca. A payload with no data_source means the
      // backend did not say, so neither does the header.
      check('...and guesses no data source', r.dataSource === '',
        JSON.stringify(r.dataSource));
      check('...and assumes a display tier exists, as AQPI has one',
        r.hasRadarca === true);
      check('...with no product override', r.products === null);
      // No guess at which product the composite is. The rail shows no
      // participation row rather than attaching a fault to the wrong product.
      check('...and names no composite product', r.compositeProduct === '',
        JSON.stringify(r.compositeProduct));
    }
    {
      // A non-string must not reach a lookup key.
      for (const bad of [42, null, {}, ['comp_ref'], true]) {
        const r = await run({ composite_product: bad });
        check(`composite_product ${JSON.stringify(bad)} is refused`,
          r.compositeProduct === '', JSON.stringify(r.compositeProduct));
      }
    }

    console.log('\nunknown overlay names are dropped, not passed through:');
    {
      const r = await run({ map_overlays: ['watersheds', 'tidal_gauges', 'reservoirs'] });
      check('only known names survive',
        JSON.stringify([...r.overlays]) === JSON.stringify(['watersheds', 'reservoirs']),
        JSON.stringify(r.overlays));
    }
    {
      check('the rivers are a known one',
        (await run({ map_overlays: ['rivers'] })).overlays.join() === 'rivers');
      // burn_scars is the one overlay whose asset is per profile, so a
      // profile that lists it alone must keep it rather than fall through
      // to the "absent key" default of every overlay.
      const r = await run({ map_overlays: ['burn_scars'] });
      check('a lone burn_scars list survives intact',
        JSON.stringify([...r.overlays]) === JSON.stringify(['burn_scars']),
        JSON.stringify(r.overlays));
    }

    console.log('\nthe profile slug is constrained, because it builds a path:');
    {
      // It is interpolated into /data/burn-scars-<profile>.json, so a value
      // with a slash or a dot would climb out of /data.
      const r = await run({ profile: 'xqpi' });
      check('a plain slug passes through', r.profile === 'xqpi', r.profile);
    }
    for (const [label, value] of [
      ['path traversal', '../../etc/passwd'],
      ['a bare slash', 'a/b'],
      ['a dot segment', '..'],
      ['an extension', 'aqpi.json'],
      ['a percent escape', '%2e%2e'],
      ['an absolute URL', 'https://evil.test/x'],
      ['an empty string', ''],
      ['a number', 7],
      ['null', null],
      ['uppercase', 'AQPI']
    ]) {
      const r = await run({ profile: value });
      check(`${label} yields no profile`, r.profile === '', String(r.profile));
    }
    {
      // The unknown profile is '' and NOT 'aqpi', unlike every other
      // fallback in this module. The others are cosmetic; this one picks a
      // geographic dataset, and guessing 'aqpi' on an XQPI deployment draws
      // Northern California perimeters 375 km off the map it is watching.
      const r = await run({ version: '0.5.6' });
      check('an older backend names no profile', r.profile === '', r.profile);
      const f = await resolveHomeView(BAY, boom);
      check('a failed fetch names no profile', f.profile === '', f.profile);
      check('...and does NOT guess aqpi', f.profile !== 'aqpi', f.profile);
      check('...while still identifying as AQPI everywhere cosmetic',
        f.name === 'AQPI Sentinel', f.name);
    }

    console.log(failures.length
      ? `\n${failures.length} FAILED: ${failures.join(', ')}`
      : '\nall site assertions passed');
    return failures.length ? 1 : 0;
  })();
}
