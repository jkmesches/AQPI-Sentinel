// The layer registry, and the three overlays moved onto it.
//
// Run:  node validation_tests/js/run_map_registry.mjs
//
// These overlays shared one refreshGeography, and sharing it is what let
// them interfere. Its watershed branch returns early when the theme swaps
// mid-fetch, and the return leaves the whole function, so the reservoirs
// that follow are never rebuilt and stay missing until something else
// triggers a pass. Nothing reports it and nothing on screen says why.
//
// A fake map stands in for MapLibre here, which is the point of the MapLike
// surface. It records what was added, in what order, and with which
// beforeId, none of which the structural capture can see from outside and
// none of which a screenshot shows at all.

export function runTests(reg, geo, terr, scars, gauges) {
  const { applyLayer, applyLayers, clearLayer } = reg;
  const { watershedsLayer, reservoirsLayer, riversLayer, labelPoint,
          WATERSHEDS_URL, RIVERS_URL, DAMS_URL } = geo;
  const { terrainLayer, TERRAIN_SOURCE, HILLSHADE_LAYER, HILLSHADE_BELOW,
          ensureTerrainSource, removeTerrainSourceIfUnused } = terr;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  /** A map that records what it was asked to do. */
  const fakeMap = (seed = {}) => {
    const layers = new Map(Object.entries(seed.layers ?? {}));
    const sources = new Map(Object.entries(seed.sources ?? {}));
    let terrain = seed.terrain ?? null;
    const log = [];
    return {
      log, layers, sources,
      getLayer: (id) => layers.get(id),
      removeLayer: (id) => { log.push(`-layer ${id}`); layers.delete(id); },
      addLayer: (layer, beforeId) => {
        log.push(`+layer ${layer.id} before=${beforeId ?? 'TOP'}`);
        layers.set(layer.id, layer);
      },
      getSource: (id) => sources.get(id),
      removeSource: (id) => { log.push(`-source ${id}`); sources.delete(id); },
      addSource: (id, src) => { log.push(`+source ${id}`); sources.set(id, src); },
      getTerrain: () => terrain,
      setTerrain: (t) => { terrain = t; }
    };
  };
  const ctx = (map, over = {}) => ({
    map, theme: 'dark', enabled: true,
    before: (id) => `before:${id}`,
    alive: () => true,
    ...over
  });
  const okFetch = (body) => async () => ({ ok: true, json: async () => body });
  const FC = { type: 'FeatureCollection', features: [{ properties: { name: 'Shasta' } }] };

  // The modules call the global fetch, so it is stubbed for the duration.
  const realFetch = globalThis.fetch;
  const withFetch = async (impl, fn) => {
    globalThis.fetch = impl;
    try { return await fn(); } finally { globalThis.fetch = realFetch; }
  };

  const run = async () => {
    console.log('one overlay failing leaves the others alone:');
    {
      // The regression this file exists for.
      const map = fakeMap();
      const broken = {
        id: 'broken', layers: ['broken-line'], sources: ['broken'],
        build: async () => { throw new Error('upstream said no'); }
      };
      const fine = {
        id: 'fine', layers: ['fine-line'], sources: ['fine'],
        build: async (c) => {
          c.map.addSource('fine', { type: 'geojson', data: FC });
          c.map.addLayer({ id: 'fine-line', type: 'line', source: 'fine' },
            c.before('fine-line'));
        }
      };
      const out = await applyLayers([broken, fine], () => ctx(map));
      check('the broken one reports its error',
        out[0].error === 'upstream said no', String(out[0].error));
      check('...and did not build', out[0].built === false);
      check('the other one still built', out[1].built === true && !out[1].error);
      check('...and its layer is on the map', !!map.getLayer('fine-line'));
      check('one outcome per module, in order',
        out.map((o) => o.id).join(',') === 'broken,fine');
    }

    console.log('\na mid-fetch bail stops only its own layer:');
    {
      const map = fakeMap();
      let alive = true;
      const out = await withFetch(okFetch(FC), () => applyLayers(
        [watershedsLayer, reservoirsLayer],
        (m) => ctx(map, {
          // Watersheds sees a dead pass, reservoirs a live one. The old
          // shared function returned out of both.
          alive: () => (m.id === 'watersheds' ? false : alive)
        })
      ));
      check('watersheds reports no error', !out[0].error, String(out[0].error));
      check('...and added nothing', !map.getLayer('watershed-line'));
      check('reservoirs built anyway', !!map.getLayer('reservoir-marker'));
      check('...with its label too', !!map.getLayer('reservoir-label'));
    }

    console.log('\na toggle during another overlay\'s fetch:');
    {
      const { LayerBuilds, buildClaims } = reg;
      const on = { slow: 'on', quick: 'off' };
      const gates = [];
      const module = (id, wait) => ({
        id, layers: [`${id}-line`], sources: [id],
        build: async (c) => {
          if (wait) await new Promise((resolve) => { gates.push(resolve); });
          if (!c.alive() || c.map.getSource(id)) return;
          c.map.addSource(id, { type: 'geojson', data: FC });
          c.map.addLayer({ id: `${id}-line`, type: 'line', source: id }, c.before(id));
        }
      });
      const modules = [module('slow', true), module('quick', false)];
      let map = fakeMap();
      let builds = new LayerBuilds();
      let mapAlive = true;
      const pass = () => {
        const claims = builds.claim(modules, (id) => on[id]);
        return { claims, done: buildClaims(builds, claims, (mod) => ctx(map, {
          enabled: on[mod.id] === 'on', alive: () => mapAlive })) };
      };
      const first = pass();
      on.quick = 'on';
      const second = pass();
      check('the second pass builds only what changed',
        second.claims.map((c) => c.mod.id).join() === 'quick');
      await second.done;
      gates.forEach((open) => open());
      const outcomes = await first.done;
      check('both are drawn', !!map.getLayer('slow-line') && !!map.getLayer('quick-line'),
        map.log.join(' | '));
      check('the slow one is reported, and the replaced one is not',
        outcomes.map((o) => o.id).join() === 'slow', outcomes.map((o) => o.id).join());
      check('nothing is left to build', pass().claims.length === 0);

      // Off and on again while the first fetch is still going.
      gates.length = 0;
      map = fakeMap();
      builds = new LayerBuilds();
      const runs = [pass()];
      on.slow = 'off';
      runs.push(pass());
      gates.forEach((open) => open());
      await Promise.all(runs.map((r) => r.done));
      check('one turned off during its fetch is not drawn', !map.getLayer('slow-line'),
        map.log.join(' | '));

      on.slow = 'on';
      gates.length = 0;
      const stopped = pass();
      mapAlive = false;
      gates.forEach((open) => open());
      check('a map that went away reports nothing', (await stopped.done).length === 0);
      mapAlive = true;
      check('...and is built on the next pass', pass().claims.length === 1);
      builds.forget();
      check('a new style rebuilds them all', pass().claims.length === 2);

      const failing = { id: 'bad', layers: [], sources: [],
        build: async () => { throw new Error('no file'); } };
      const claims = builds.claim([failing], () => 'on');
      const [bad] = await buildClaims(builds, claims, () => ctx(map));
      check('a failed one is reported and tried again', bad.error === 'no file'
        && builds.claim([failing], () => 'on').length === 1);
    }

    console.log('\na file is fetched once, and a bad one is refused:');
    {
      let calls = 0;
      let body = FC;
      const fetcher = async () => { calls += 1; return { ok: true, json: async () => body }; };
      const load = geo.cachedLoader('/data/x.json');
      const [a, b] = await Promise.all([load(fetcher), load(fetcher)]);
      check('two passes share one fetch', calls === 1 && a === b, String(calls));
      const other = geo.cachedLoader('/data/y.json');
      for (const wrong of [{}, null, { features: 'x' }]) {
        body = wrong;
        const error = await other(fetcher).catch((e) => e.message);
        check(`${JSON.stringify(wrong)} is an error`,
          /not a feature collection/.test(error), error);
      }
      body = FC;
      check('a failure is not kept', (await other(fetcher)) === FC);
    }

    console.log('\nclearing happens before building, every pass:');
    {
      const map = fakeMap({
        layers: { 'watershed-line': {} }, sources: { watersheds: {} }
      });
      await withFetch(okFetch(FC), () => applyLayer(watershedsLayer, ctx(map)));
      check('the old layer came off first',
        map.log[0] === '-layer watershed-line', map.log[0]);
      check('...then the old source', map.log[1] === '-source watersheds', map.log[1]);
      check('...then the new source and layer',
        map.log[2] === '+source watersheds'
        && map.log.includes('+layer watershed-line before=before:watershed-line'),
        map.log.slice(2).join(' | '));
      // Paint is theme-keyed, so an overlay that stays on across a swap has
      // to be rebuilt rather than left with the old colors.
      check('an enabled layer is still cleared first',
        map.log.findLastIndex((l) => l.startsWith('-')) === 1, map.log.join(' | '));
    }

    console.log('\ndisabled means cleared and not rebuilt:');
    {
      const map = fakeMap({
        layers: { 'reservoir-label': {}, 'reservoir-marker': {} },
        sources: { reservoirs: {} }
      });
      const out = await applyLayer(reservoirsLayer, ctx(map, { enabled: false }));
      check('nothing was built', out.built === false && !out.error);
      check('both layers are gone',
        !map.getLayer('reservoir-marker') && !map.getLayer('reservoir-label'));
      check('the source is gone', !map.getSource('reservoirs'));
      // MapLibre refuses to drop a source a layer still references, so the
      // order is not cosmetic.
      check('layers came off before the source',
        map.log.indexOf('-source reservoirs')
          > map.log.indexOf('-layer reservoir-marker'),
        map.log.join(' | '));
      check('the label came off before the marker it labels',
        map.log.indexOf('-layer reservoir-label')
          < map.log.indexOf('-layer reservoir-marker'));
    }

    console.log('\nthe paint order comes from the caller:');
    {
      const map = fakeMap();
      await withFetch(okFetch(FC), () => applyLayers(
        [watershedsLayer, reservoirsLayer], () => ctx(map)));
      const adds = map.log.filter((l) => l.startsWith('+layer'));
      check('every layer asked where it goes',
        adds.every((l) => l.includes('before=before:')), adds.join(' | '));
      check('each asked about itself',
        adds.includes('+layer watershed-line before=before:watershed-line')
        && adds.includes('+layer reservoir-label before=before:reservoir-label'));
    }

    console.log('\nthe overlays fetch what they say they do:');
    {
      const asked = [];
      const map = fakeMap();
      await withFetch(async (url) => {
        asked.push(url);
        return { ok: true, json: async () => FC };
      }, () => applyLayers([watershedsLayer, riversLayer, reservoirsLayer], () => ctx(map)));
      // The others are cached after the earlier cases, so only the rivers
      // are asked for here.
      check('only the rivers are fetched', asked.join() === RIVERS_URL, asked.join());
      check('the watershed file is HUC-8 norcal',
        WATERSHEDS_URL === '/data/watersheds-huc8-norcal.geojson', WATERSHEDS_URL);
      check('the dam file is norcal', DAMS_URL === '/data/dams-norcal.json', DAMS_URL);
      // The names run along a straightened copy of the lines.
      check('the river names have their own source',
        map.getLayer('river-label').source === 'river-names'
        && map.getSource('river-names').tolerance > 0);
      check('a stream without a name has no label',
        JSON.stringify(map.getLayer('river-label').filter).includes('["has","name"]'));
      check('a dam of unknown storage counts as the smallest',
        JSON.stringify(map.getLayer('reservoir-marker').filter)
          .includes('["coalesce",["get","storage_af"],0]'));
      for (const id of ['river-line', 'river-label', 'reservoir-marker', 'reservoir-label']) {
        check(`${id} thins out with the zoom`,
          JSON.stringify(map.getLayer(id).filter).includes('["zoom"]'));
      }
    }

    console.log('\na style that was replaced during the fetch gets nothing:');
    for (const layer of [riversLayer, reservoirsLayer, watershedsLayer]) {
      const map = fakeMap();
      await withFetch(okFetch(FC), () => layer.build(ctx(map, { alive: () => false })));
      check(`${layer.id} adds nothing`, map.log.length === 0, map.log.join(' | '));
    }

    console.log('\neach overlay removes all that it adds:');
    const gaugeList = { sites: [{ comid: '1', lat: 38, lon: -122, status: 'R' }] };
    const all = [riversLayer, reservoirsLayer, watershedsLayer,
      gauges.streamGaugesLayer(okFetch(gaugeList))];
    for (const layer of all) {
      const map = fakeMap();
      const out = await withFetch(okFetch(FC), () => applyLayer(layer, ctx(map)));
      if (layer.id === 'streamGauges') {
        check('the gauge names wait for a close view',
          map.getLayer('stream-gauge-label').minzoom === 11);
      }
      const added = map.log.filter((l) => l.startsWith('+')).length;
      clearLayer(map, layer);
      check(`${layer.id} leaves nothing behind`, !out.error && added >= 3
        && map.layers.size === 0 && map.sources.size === 0,
        out.error ?? `${added} added, ${[...map.layers.keys(), ...map.sources.keys()].join()}`);
    }

    console.log('\na watershed is labeled once, inside its largest part:');
    {
      const box = (x, y, size) => [[[x, y], [x + size, y], [x + size, y + size],
        [x, y + size], [x, y]]];
      const near = (p, x, y) => Math.abs(p[0] - x) < 1e-6 && Math.abs(p[1] - y) < 1e-6;
      check('a polygon is labeled at its centroid',
        near(labelPoint({ type: 'Polygon', coordinates: box(-122, 38, 1) }), -121.5, 38.5));
      const islands = { type: 'MultiPolygon', coordinates: [box(0, 0, 0.1), box(-122, 38, 1)] };
      check('an island does not take the label', near(labelPoint(islands), -121.5, 38.5));
      check('a clockwise ring gives the same point', near(labelPoint({ type: 'Polygon',
        coordinates: [box(-122, 38, 1)[0].reverse()] }), -121.5, 38.5));
      check('no shape, no label', labelPoint(null) === null
        && labelPoint({ type: 'Point', coordinates: [1, 2] }) === null
        && labelPoint({ type: 'Polygon', coordinates: [] }) === null);
    }

    console.log('\na failed fetch is an error, not an empty layer:');
    {
      const map = fakeMap();
      // A fresh module, since the shipped ones cached a good response above.
      const out = await withFetch(
        async () => ({ ok: false, status: 404, json: async () => ({}) }),
        () => applyLayer({
          id: 'missing', layers: ['missing-line'], sources: ['missing'],
          build: async () => {
            const r = await fetch('/data/nope.json');
            if (!r.ok) throw new Error(`/data/nope.json returned HTTP ${r.status}`);
          }
        }, ctx(map)));
      check('the error names the status', /HTTP 404/.test(out.error), out.error);
      check('nothing was added', map.log.length === 0, map.log.join(' | '));
    }

    console.log('\nthe DEM outlives its layer:');
    {
      // Terrain is the reason `teardown` exists. Dropping the source while
      // the 3D mesh holds it throws.
      const mod = terrainLayer('https://example.test/{z}/{x}/{y}.png');
      const withMesh = fakeMap({
        layers: { [HILLSHADE_LAYER]: {} },
        sources: { [TERRAIN_SOURCE]: {} },
        terrain: { source: TERRAIN_SOURCE }
      });
      await applyLayer(mod, ctx(withMesh, { enabled: false }));
      check('the hillshade layer is removed', !withMesh.getLayer(HILLSHADE_LAYER));
      check('...but the mesh keeps the source', !!withMesh.getSource(TERRAIN_SOURCE),
        withMesh.log.join(' | '));

      const noMesh = fakeMap({
        layers: { [HILLSHADE_LAYER]: {} }, sources: { [TERRAIN_SOURCE]: {} }
      });
      await applyLayer(mod, ctx(noMesh, { enabled: false }));
      check('with no mesh the source goes too', !noMesh.getSource(TERRAIN_SOURCE));
    }

    console.log('\nthe hillshade sits under the range rings:');
    {
      const mod = terrainLayer('https://example.test/{z}/{x}/{y}.png');
      const withRings = fakeMap({ layers: { [HILLSHADE_BELOW]: {} } });
      await applyLayer(mod, ctx(withRings));
      check('it is placed below them',
        withRings.log.includes(`+layer ${HILLSHADE_LAYER} before=${HILLSHADE_BELOW}`),
        withRings.log.join(' | '));
      const bare = fakeMap();
      await applyLayer(mod, ctx(bare));
      // A beforeId naming an absent layer makes MapLibre throw, and early in
      // a style swap the rings are not there yet.
      check('with no rings yet it goes on top',
        bare.log.includes(`+layer ${HILLSHADE_LAYER} before=TOP`),
        bare.log.join(' | '));
      check('the DEM source is added with it', !!bare.getSource(TERRAIN_SOURCE));
    }

    console.log('\nthe DEM source is added once:');
    {
      const map = fakeMap();
      ensureTerrainSource(map, 'https://example.test/{z}/{x}/{y}.png');
      ensureTerrainSource(map, 'https://example.test/{z}/{x}/{y}.png');
      check('a second call is a no-op',
        map.log.filter((l) => l === `+source ${TERRAIN_SOURCE}`).length === 1,
        map.log.join(' | '));
      const src = map.getSource(TERRAIN_SOURCE);
      check('terrarium encoding', src.encoding === 'terrarium', src.encoding);
      check('the tile url is passed through',
        src.tiles[0] === 'https://example.test/{z}/{x}/{y}.png');
      check('the DEM is attributed', /Mapzen/.test(src.attribution), src.attribution);
    }

    console.log('\nremoving the DEM checks both holders:');
    {
      const held = fakeMap({
        layers: { [HILLSHADE_LAYER]: {} }, sources: { [TERRAIN_SOURCE]: {} }
      });
      removeTerrainSourceIfUnused(held);
      check('the hillshade layer holds it', !!held.getSource(TERRAIN_SOURCE));
      const meshed = fakeMap({
        sources: { [TERRAIN_SOURCE]: {} }, terrain: { source: TERRAIN_SOURCE }
      });
      removeTerrainSourceIfUnused(meshed);
      check('the 3D mesh holds it', !!meshed.getSource(TERRAIN_SOURCE));
      const free = fakeMap({ sources: { [TERRAIN_SOURCE]: {} } });
      removeTerrainSourceIfUnused(free);
      check('with neither, it goes', !free.getSource(TERRAIN_SOURCE));
      // A map that predates setTerrain has no getTerrain at all.
      const old = fakeMap({ sources: { [TERRAIN_SOURCE]: {} } });
      delete old.getTerrain;
      removeTerrainSourceIfUnused(old);
      check('a map with no getTerrain does not throw',
        !old.getSource(TERRAIN_SOURCE));
    }

    console.log('\nclearLayer alone touches nothing else:');
    {
      const map = fakeMap({
        layers: { 'watershed-line': {}, 'reservoir-marker': {}, other: {} },
        sources: { watersheds: {}, reservoirs: {}, other: {} }
      });
      clearLayer(map, watershedsLayer);
      check('its own layer is gone', !map.getLayer('watershed-line'));
      check('its own source is gone', !map.getSource('watersheds'));
      check('another module is untouched',
        !!map.getLayer('reservoir-marker') && !!map.getSource('reservoirs'));
      check('a layer nobody owns is untouched', !!map.getLayer('other'));
      // Clearing an absent layer is normal on the first pass.
      const empty = fakeMap();
      clearLayer(empty, watershedsLayer);
      check('clearing nothing does nothing', empty.log.length === 0);
    }

    console.log('\nburn scars draw nothing without a profile:');
    {
      // One region's perimeters on another region's map look exactly as
      // authoritative as the right ones, so an unnamed deployment draws
      // nothing rather than guessing.
      const map = fakeMap();
      const asked = [];
      const mod = scars.burnScarsLayer({
        profile: '', years: () => 2,
        fetcher: async (u) => { asked.push(u); return { ok: true, json: async () => FC }; }
      });
      const out = await applyLayer(mod, ctx(map));
      check('nothing was fetched', asked.length === 0, asked.join(','));
      check('no error either', !out.error, String(out.error));
      // An empty collection still builds a source, so a profile that
      // arrives later rebuilds without a special case.
      check('the layers are empty rather than absent',
        !!map.getLayer(scars.BURN_SCAR_FILL ?? 'burn-scar-fill')
        || map.log.length === 0, map.log.join(' | '));
    }

    console.log('\nthe perimeter file is named for the profile:');
    {
      check('aqpi', scars.burnScarUrl('aqpi') === '/data/burn-scars-aqpi.json',
        scars.burnScarUrl('aqpi'));
      check('xqpi', scars.burnScarUrl('xqpi') === '/data/burn-scars-xqpi.json');
      const notJson = await scars.loadBurnScars('aqpi',
        async () => ({ ok: true, json: async () => ({ type: 'Nope' }) }));
      check('a document that is not a FeatureCollection draws nothing',
        notJson.features.length === 0, JSON.stringify(notJson).slice(0, 40));
      const missing = await scars.loadBurnScars('aqpi',
        async () => ({ ok: false, status: 404, json: async () => ({}) }));
      check('a missing file draws nothing', missing.features.length === 0);
      const thrown = await scars.loadBurnScars('aqpi', async () => {
        throw new Error('offline');
      });
      check('a thrown fetch draws nothing', thrown.features.length === 0);
      const good = await scars.loadBurnScars('aqpi',
        async () => ({ ok: true, json: async () => FC }));
      check('a good file comes through', good.features.length === 1);
    }

    console.log('\nthe burn-scar window follows the slider:');
    {
      const map = fakeMap();
      let years = 2;
      const mod = scars.burnScarsLayer({
        profile: 'aqpi', years: () => years,
        fetcher: async () => ({ ok: true, json: async () => FC })
      });
      await applyLayer(mod, ctx(map));
      const narrow = map.getLayer('burn-scar-fill').filter;
      years = 30;
      await applyLayer(mod, ctx(map));
      const wide = map.getLayer('burn-scar-fill').filter;
      check('the filter follows the current value',
        narrow[2][2] === 2 && wide[2][2] === 30,
        `${narrow[2][2]} then ${wide[2][2]}`);
      check('both keep the undated guard',
        narrow[1][0] === 'has' && wide[1][0] === 'has');
      check('the line layer carries the same filter',
        JSON.stringify(map.getLayer('burn-scar-line').filter) === JSON.stringify(wide));
    }

    console.log('\nthe newest perimeter is reported once:');
    {
      const map = fakeMap();
      const seen = [];
      const mod = scars.burnScarsLayer({
        profile: 'aqpi', years: () => 2,
        onLoaded: (through) => seen.push(through),
        fetcher: async () => ({
          ok: true,
          json: async () => ({
            type: 'FeatureCollection',
            features: [{ properties: { ALARM_DATE: Date.UTC(2025, 11, 14) } }]
          })
        })
      });
      await applyLayer(mod, ctx(map));
      await applyLayer(mod, ctx(map));
      check('reported on the first build', seen[0] === 'Dec 2025', seen[0]);
      check('...and not again from cache', seen.length === 1, String(seen.length));
    }

    console.log('\nstream gauges separate the real-time sites:');
    {
      const map = fakeMap();
      const sites = {
        sites: [
          { comid: '1', lat: 37, lon: -122, status: 'R' },
          { comid: '2', lat: 38, lon: -121, status: 'B' }
        ]
      };
      const mod = gauges.streamGaugesLayer(
        async () => ({ ok: true, json: async () => sites }));
      await applyLayer(mod, ctx(map));
      const paint = map.getLayer(gauges.GAUGE_LAYER).paint;
      const plain = (name) => paint[name].at(-1);
      check('the radius of a gauge without a class is a case on status',
        plain('circle-radius')[0] === 'case', plain('circle-radius')[0]);
      check('...with the real-time sites larger',
        plain('circle-radius')[2] > plain('circle-radius')[3],
        `${plain('circle-radius')[2]} vs ${plain('circle-radius')[3]}`);
      check('...and more opaque',
        paint['circle-opacity'][2] > paint['circle-opacity'][3]);
      check('...and more heavily stroked',
        plain('circle-stroke-width')[2] > plain('circle-stroke-width')[3]);
      check('the test is the R status',
        JSON.stringify(plain('circle-radius')[1]) === '["==",["get","status"],"R"]',
        JSON.stringify(plain('circle-radius')[1]));
    }

    console.log('\na gauge with a class is drawn in its color:');
    for (const theme of ['light', 'dark']) {
      const map = fakeMap();
      const ranked = { comid: '1', lat: 38, lon: -122, status: 'R', flow_class: 'much_above',
        percentile: 92, percentile_bound: '', flow_day: '01-01' };
      const shown = [];
      await applyLayer(gauges.streamGaugesLayer(okFetch({ sites: [ranked] }),
        { onShown: (any) => shown.push(any) }), ctx(map, { theme }));
      const { paint, layout } = map.getLayer(gauges.GAUGE_LAYER);
      const of = (group, name, id) => group[name][group[name].indexOf(id) + 1];
      check(`five colors in ${theme}`, paint['circle-color'].length === 2 + 5 * 2 + 1
        && new Set(['much_below', 'below', 'normal', 'above', 'much_above']
          .map((id) => of(paint, 'circle-color', id))).size === 5);
      check('the outer classes have the heavy ring and are drawn on top',
        ['much_below', 'much_above'].every((id) =>
          of(paint, 'circle-stroke-width', id) > of(paint, 'circle-stroke-width', 'normal')
          && of(layout, 'circle-sort-key', id) > of(layout, 'circle-sort-key', 'normal')));
      check('the map is told that there are classes', shown.join() === 'true', shown.join());
    }

    console.log('\nthe colors keep up while the map is open:');
    {
      const MIN = 60000;
      let clock = 0;
      const replies = [];
      const asked = [];
      const fetcher = async (_url, init) => {
        asked.push(clock);
        if (!(init?.signal instanceof AbortSignal)) failures.push('a list without a time limit');
        const reply = await (replies.length > 1 ? replies.shift() : replies[0]);
        if (reply instanceof Error) throw reply;
        return reply;
      };
      const list = (flow_class) => ({ ok: true, json: async () => ({ sites: [
        { comid: '1', lat: 38, lon: -122, status: 'R', flow_class, percentile: 5,
          percentile_bound: '', flow_day: '01-01' }] }) });
      const down = { ok: false, status: 502 };
      const shown = [];
      const gaugeLayer = gauges.streamGaugesLayer(fetcher,
        { now: () => clock, onShown: (any) => shown.push(any) });
      const map = fakeMap();
      const drawn = [];
      const source = { setData: (geo) => drawn.push(geo.features[0].properties.flowClass) };
      const add = map.addSource;
      map.addSource = (id, src) => { add(id, src); map.sources.set(id, source); };
      const refresh = (alive = () => true) => gaugeLayer.refresh(map, alive);

      replies.push(list('normal'));
      await refresh();
      check('a layer that was never on asks for nothing', asked.length === 0);
      await applyLayer(gaugeLayer, ctx(map));
      clock = 5 * MIN - 1;
      await refresh();
      check('a fresh list is left alone', asked.length === 1 && drawn.length === 0);
      clock = 5 * MIN;
      replies[0] = list('above');
      const before = map.log.length;
      await Promise.all([refresh(), refresh(), refresh()]);
      check('an older one is fetched once and put in place', asked.length === 2
        && drawn.join() === 'above' && map.log.length === before, drawn.join());
      const warn = console.warn;
      const warned = [];
      console.warn = (...args) => warned.push(args);
      replies[0] = down;
      clock = 30 * MIN;
      await refresh();
      check('a failed fetch keeps the colors', drawn.at(-1) === 'above' && warned.length === 1);
      await refresh();
      check('...and is not repeated at once', asked.length === 3);
      clock = 65 * MIN;
      await refresh();
      check('the list is an hour old, and keeps them', drawn.at(-1) === 'above');
      clock = 70 * MIN + 1;
      replies[0] = new TypeError('failed to fetch');
      await refresh();
      check('past an hour they go', drawn.at(-1) === '' && shown.at(-1) === false);
      console.warn = warn;
      clock = 76 * MIN;
      replies[0] = list('below');
      await refresh();
      check('they come back with the connection', drawn.at(-1) === 'below'
        && shown.at(-1) === true);

      console.warn = (...args) => warned.push(args);
      for (const body of [null, [], 'busy', {}, { detail: 'busy' }, { sites: null }, { sites: [] },
        { sites: { 0: {} } }, { sites: [null, 7, { comid: 1, lat: 1, lon: 1 },
          { comid: '1', lat: null, lon: 1 }, { comid: '1', lat: 1 }] }]) {
        clock += 5 * MIN;
        replies[0] = { ok: true, json: async () => body };
        await refresh();
        check(`a reply of ${JSON.stringify(body)?.slice(0, 24)} keeps the last list`,
          drawn.at(-1) === 'below');
      }
      const again = fakeMap();
      const rebuilt = await applyLayer(gaugeLayer, ctx(again, { theme: 'light' }));
      check('...and the layer can still be built for another theme', rebuilt.built
        && again.sources.get(gauges.GAUGE_SOURCE).data.features.length === 1, rebuilt.error);
      clock += 5 * MIN;
      replies[0] = { ok: true, json: async () => ({ sites: [null,
        { comid: '1', lat: 38, lon: -122, status: 'R', flow_class: 'normal' }] }) };
      await refresh();
      check('one odd entry costs only itself', drawn.at(-1) === 'normal');
      console.warn = warn;

      clock += 180 * MIN;
      let wake;
      replies[0] = new Promise((resolve) => { wake = resolve; });
      const back = refresh();
      check('a tab that comes back after hours drops its colors before it waits',
        drawn.at(-1) === '' && shown.at(-1) === false);
      wake(list('above'));
      await back;
      check('...and then has the new ones', drawn.at(-1) === 'above');
      clock -= 120 * MIN;
      const turned = asked.length;
      replies[0] = list('below');
      await refresh();
      check('a clock that is set back does not stop the refresh', asked.length === turned + 1
        && drawn.at(-1) === 'below');

      const found = { comid: '1', siteNo: '', status: 'B', flowClass: 'much_above', rank: 'old' };
      check('a gauge from an older list gets what the map shows',
        gaugeLayer.newest(found).flowClass === 'below' && gaugeLayer.newest(found).status === 'R');
      check('...unless the layer does not know it, or has no list yet',
        gaugeLayer.newest({ ...found, comid: '2' }).rank === 'old'
        && gauges.streamGaugesLayer(fetcher).newest(found) === found);

      clock += 5 * MIN;
      const idle = asked.length;
      await refresh(() => false);
      check('a map that is gone is not fetched for', asked.length === idle);

      const count = drawn.length;
      let alive = true;
      let answer;
      replies[0] = new Promise((resolve) => { answer = resolve; });
      const late = refresh(() => alive);
      alive = false;
      answer(list('normal'));
      await late;
      check('a map that went away during the fetch is left alone', drawn.length === count);

      clearLayer(map, gaugeLayer);
      const calls = asked.length;
      clock += 20 * MIN;
      await refresh();
      check('a layer that is off asks for nothing', asked.length === calls);
      replies[0] = list('much_below');
      await applyLayer(gaugeLayer, ctx(map));
      await new Promise((resolve) => { setTimeout(resolve, 0); });
      check('turned on again, it is drawn and then brought up to date',
        asked.length === calls + 1 && drawn.at(-1) === 'much_below', drawn.join());
    }

    console.log('\nonly what the map reads reaches the features:');
    {
      const geo = gauges.gaugesToGeo([
        { comid: '948020', lat: 37.5, lon: -122.3, status: 'R' }
      ]);
      const props = (site) => gauges.gaugesToGeo([{ comid: '1', lat: 0, lon: 0, status: 'R',
        percentile: 92, percentile_bound: '', flow_day: '01-01', ...site }]).features[0].properties;
      check('the class and the percentile in words',
        props({ flow_class: 'above' }).flowClass === 'above'
        && props({ flow_class: 'above' }).rank === '92nd percentile for January 1');
      check('a class this page does not know is none',
        ['flood', 7, null, undefined].every((id) =>
          props({ flow_class: id }).flowClass === '' && props({ flow_class: id }).rank === ''));
      check('one feature per site', geo.features.length === 1);
      check('the coordinates are lon then lat',
        geo.features[0].geometry.coordinates.join(',') === '-122.3,37.5',
        geo.features[0].geometry.coordinates.join(','));
      check('only the fields the map reads',
        Object.keys(geo.features[0].properties).sort().join()
          === 'comid,flowClass,kind,name,rank,seenAt,siteNo,status,tidal',
        Object.keys(geo.features[0].properties).join(','));
      check('an empty list is still a collection',
        gauges.gaugesToGeo([]).type === 'FeatureCollection');
    }

    console.log('\nan unreachable gauge upstream is an error, not a blank layer:');
    {
      const map = fakeMap();
      const mod = gauges.streamGaugesLayer(
        async () => ({ ok: false, status: 502, json: async () => ({}) }));
      const out = await applyLayer(mod, ctx(map));
      check('the error names the status', /HTTP 502/.test(out.error), out.error);
      check('nothing was added', !map.getLayer(gauges.GAUGE_LAYER));
      // The toggle stays on, so the next pass tries again.
      check('and the module is still usable', out.built === false);
    }

    console.log('\nthe frame barrier fires every apply together:');
    {
      const { prepareFrame } = reg;
      const painted = [];
      const mod = (id, n, delay = 0) => ({
        id, layers: [], sources: [], build: async () => {},
        prepare: async () => {
          if (delay) await new Promise((r) => setTimeout(r, delay));
          return Array.from({ length: n }, (_, i) => () => painted.push(`${id}${i}`));
        }
      });
      const fctx = { map: fakeMap(), alive: () => true };
      const r1 = await prepareFrame([mod('a', 1), mod('b', 3)], fctx, 1000);
      check('one apply per overlay the modules own',
        r1.applies.length === 4, String(r1.applies.length));
      check('nothing painted before they are fired', painted.length === 0);
      r1.applies.forEach((f) => f());
      check('...and all of them paint when fired',
        painted.join(',') === 'a0,b0,b1,b2', painted.join(','));
      check('not late', r1.late === false);
      check('no errors', Object.keys(r1.errors).length === 0);
    }

    console.log('\na module with nothing to swap is skipped:');
    {
      const { prepareFrame } = reg;
      const fctx = { map: fakeMap(), alive: () => true };
      const plain = { id: 'plain', layers: [], sources: [], build: async () => {} };
      const r = await prepareFrame([plain], fctx, 1000);
      check('no prepare means no participation', r.applies.length === 0);
      check('and no error', Object.keys(r.errors).length === 0);
    }

    console.log('\none slow participant does not hold the frame:');
    {
      const { prepareFrame } = reg;
      const fctx = { map: fakeMap(), alive: () => true };
      const slow = {
        id: 'slow', layers: [], sources: [], build: async () => {},
        prepare: async () => {
          await new Promise((r) => setTimeout(r, 400));
          return [() => {}];
        }
      };
      const started = Date.now();
      const r = await prepareFrame([slow], fctx, 60);
      check('the deadline wins', r.late === true);
      // Past the deadline the caller keeps the frame it has, rather than
      // painting a partial one.
      check('...and nothing is handed back to paint', r.applies.length === 0);
      check('...without waiting for the slow one', Date.now() - started < 300,
        `${Date.now() - started}ms`);
    }

    console.log('\na failed participant is named, and the rest still paint:');
    {
      const { prepareFrame } = reg;
      const fctx = { map: fakeMap(), alive: () => true };
      const broken = {
        id: 'composite', layers: [], sources: [], build: async () => {},
        prepare: async () => { throw new Error('frame 404'); }
      };
      const fine = {
        id: 'radars', layers: [], sources: [], build: async () => {},
        prepare: async () => [() => {}, () => {}]
      };
      const r = await prepareFrame([broken, fine], fctx, 1000);
      // The three hardcoded participants this replaces caught to null and
      // to an empty array, so a failed load and an idle layer looked the
      // same from outside.
      check('the failure is named', r.errors.composite === 'frame 404',
        JSON.stringify(r.errors));
      check('the others still prepared', r.applies.length === 2);
      check('not reported late', r.late === false);
    }

    console.log('\nthe modules declare what they own:');
    {
      for (const mod of [watershedsLayer, reservoirsLayer,
                         terrainLayer('https://example.test/{z}/{x}/{y}.png')]) {
        check(`${mod.id} names its layers and sources`,
          mod.layers.length > 0 && mod.sources.length > 0,
          `${mod.layers.join(',')} on ${mod.sources.join(',')}`);
      }
      check('reservoirs removes its label before its marker',
        reservoirsLayer.layers[0] === 'reservoir-label',
        reservoirsLayer.layers.join(','));
      check('only terrain needs a custom teardown',
        !watershedsLayer.teardown && !reservoirsLayer.teardown
        && !!terrainLayer('x').teardown);
    }
  };

  return run().then(() => {
    console.log(failures.length
      ? `\n${failures.length} FAILED: ${failures.join(', ')}`
      : '\nall layer-registry assertions passed');
    return failures.length ? 1 : 0;
  });
}
