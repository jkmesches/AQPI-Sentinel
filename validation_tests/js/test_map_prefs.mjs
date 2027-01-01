/**
 * Persisted map settings.
 *
 * Run:  node validation_tests/js/run_map_prefs.mjs
 *
 * The dangerous direction here is restoring, not saving. Stored settings
 * outlive the things they name — a radar gets decommissioned, a product is
 * renamed, a release changes the vocabulary — and handing a stale id to
 * MapLibre produces a map that is broken on arrival, for a user who has no
 * idea why and no obvious way to recover. Worse, it is sticky: the bad value
 * is reloaded on every visit, so the map stays broken until someone clears
 * site data.
 *
 * So most of what follows is about hostile stored input: unknown ids, corrupt
 * JSON, out-of-range numbers, wrong types, and storage that throws outright.
 * The bar is that loadPrefs() always returns something a map can be built
 * from, and that Reset genuinely returns to a clean state rather than leaving
 * a legacy key behind to resurrect the old value.
 */
export function runTests(mod) {
	const { loadPrefs, savePrefs, clearPrefs, DEFAULT_PREFS, TERRAIN_PITCH } = mod;
	const failures = [];
	const check = (label, cond, detail = '') => {
		console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? '  — ' + detail : ''}`);
		if (!cond) failures.push(label);
	};

	// --- a localStorage stand-in we can corrupt and break on demand -------
	let store = new Map();
	let mode = 'ok';                       // 'ok' | 'throw-get' | 'throw-set'
	globalThis.localStorage = {
		getItem: (k) => { if (mode === 'throw-get') throw new Error('blocked'); return store.has(k) ? store.get(k) : null; },
		setItem: (k, v) => { if (mode === 'throw-set') throw new Error('quota'); store.set(k, String(v)); },
		removeItem: (k) => { store.delete(k); }
	};
	const KEY = 'sentinel-map-prefs';
	const reset = () => { store = new Map(); mode = 'ok'; };
	const VOCAB = {
		radars: ['XSCV', 'XSCW', 'CBAND'],
		composites: ['none', 'comp_ref', 'qpe_1hr'],
		moments: ['Reflectivity', 'Velocity']
	};

	// --- 1. round trip ---------------------------------------------------
	reset();
	let p = loadPrefs(VOCAB);
	check('a fresh browser gets defaults', p.composite === DEFAULT_PREFS.composite && p.activeRadars.length === 0);

	savePrefs({ ...DEFAULT_PREFS, composite: 'qpe_1hr', activeRadars: ['XSCV', 'CBAND'],
	            moment: 'Velocity', nexrad: true, opacity: 0.35, terrain: true,
	            camera: { lng: -122.4, lat: 37.8, zoom: 8.5, bearing: 12, pitch: 30 } });
	p = loadPrefs(VOCAB);
	check('selections survive a round trip',
	      p.composite === 'qpe_1hr' && p.moment === 'Velocity' &&
	      JSON.stringify(p.activeRadars) === JSON.stringify(['XSCV', 'CBAND']));
	check('toggles and opacity survive', p.nexrad === true && p.terrain === true &&
	      p.opacity === 0.35);
	check('the camera survives', p.camera && p.camera.zoom === 8.5 && p.camera.bearing === 12);
	check('the NEXRAD sites are shown by default', DEFAULT_PREFS.nexradSites === true
	      && p.nexradSites === true);
	savePrefs({ ...DEFAULT_PREFS, nexradSites: false, nexrad: true });
	p = loadPrefs(VOCAB);
	check('hiding the NEXRAD sites survives, apart from the mosaic toggle',
	      p.nexradSites === false && p.nexrad === true);
	reset();
	store.set(KEY, JSON.stringify({ composite: 'qpe_1hr' }));
	check('a blob from before the setting shows the sites', loadPrefs(VOCAB).nexradSites === true);

	// --- 2. stale vocabulary must degrade, never break -------------------
	reset();
	savePrefs({ ...DEFAULT_PREFS, activeRadars: ['XSCV', 'GONE', 'ALSO_GONE'] });
	p = loadPrefs(VOCAB);
	check('a decommissioned radar is dropped',
	      JSON.stringify(p.activeRadars) === JSON.stringify(['XSCV']), String(p.activeRadars));

	reset();
	savePrefs({ ...DEFAULT_PREFS, composite: 'removed_product', moment: 'NotAMoment' });
	p = loadPrefs(VOCAB);
	check('an unknown product falls back to the default', p.composite === DEFAULT_PREFS.composite, p.composite);
	check('an unknown moment falls back to the default', p.moment === DEFAULT_PREFS.moment, p.moment);

	// Without a vocabulary the caller cannot validate, so values are kept
	// rather than silently reset — otherwise an early load would wipe them.
	reset();
	savePrefs({ ...DEFAULT_PREFS, composite: 'something_custom' });
	check('values are preserved when no vocabulary is supplied',
	      loadPrefs().composite === 'something_custom');

	// --- 3. hostile stored input -----------------------------------------
	reset();
	store.set(KEY, '{not valid json');
	p = loadPrefs(VOCAB);
	check('corrupt JSON yields defaults, not a crash', p.composite === DEFAULT_PREFS.composite);
	check('...and the corrupt blob is discarded, not re-read forever', !store.has(KEY));

	for (const [label, blob] of [
		['null',        'null'],
		['a bare array', '[1,2,3]'],
		['a string',    '"hello"'],
		['a number',    '42']
	]) {
		reset(); store.set(KEY, blob);
		p = loadPrefs(VOCAB);
		check(`${label} yields a usable object`,
		      p && typeof p === 'object' && Array.isArray(p.activeRadars));
	}

	reset();
	store.set(KEY, JSON.stringify({ opacity: 'lots', tiltEl: 'high', nexrad: 'yes',
	                                nexradSites: 'no', activeRadars: 'XSCV',
	                                camera: 'somewhere' }));
	p = loadPrefs(VOCAB);
	check('wrong types fall back per field', p.opacity === DEFAULT_PREFS.opacity &&
	      p.tiltEl === DEFAULT_PREFS.tiltEl && p.nexrad === DEFAULT_PREFS.nexrad &&
	      p.nexradSites === DEFAULT_PREFS.nexradSites);
	check('a non-array radar list does not become a string of characters',
	      Array.isArray(p.activeRadars) && p.activeRadars.length === 0, String(p.activeRadars));
	check('a non-object camera is rejected', p.camera === null);

	// Out-of-range numbers are clamped rather than rejected: an opacity of 5
	// is a bug, but 1.0 is a better recovery than resetting the whole panel.
	reset();
	store.set(KEY, JSON.stringify({ opacity: 5, tiltEl: -3 }));
	p = loadPrefs(VOCAB);
	check('opacity is clamped into range', p.opacity === 1, String(p.opacity));
	check('tilt is clamped into range', p.tiltEl === 0, String(p.tiltEl));

	// The burn-scar age window drives a MapLibre filter and the slider's
	// value at once. A stored 0 would hide every scar while the layer reads
	// as on, which looks like a broken overlay rather than a stale setting.
	console.log('\nthe burn-scar age window stays inside the slider:');
	{
		const { BURN_SCAR_YEARS_MIN, BURN_SCAR_YEARS_MAX } = mod;
		check('the slider range is 1..5 years',
		      BURN_SCAR_YEARS_MIN === 1 && BURN_SCAR_YEARS_MAX === 5,
		      `${BURN_SCAR_YEARS_MIN}..${BURN_SCAR_YEARS_MAX}`);
		check('the default is 2 years, inside that range',
		      DEFAULT_PREFS.burnScarYears === 2
		      && DEFAULT_PREFS.burnScarYears >= BURN_SCAR_YEARS_MIN
		      && DEFAULT_PREFS.burnScarYears <= BURN_SCAR_YEARS_MAX,
		      String(DEFAULT_PREFS.burnScarYears));
		check('the layer is off by default', DEFAULT_PREFS.burnScars === false);
		for (const [label, stored, want] of [
			['zero', 0, BURN_SCAR_YEARS_MIN],
			['negative', -4, BURN_SCAR_YEARS_MIN],
			['past the maximum', 99, BURN_SCAR_YEARS_MAX],
			['a string', 'two', DEFAULT_PREFS.burnScarYears],
			['null', null, DEFAULT_PREFS.burnScarYears],
			['NaN through JSON', NaN, DEFAULT_PREFS.burnScarYears],
			['an in-range value', 4, 4]
		]) {
			reset();
			store.set(KEY, JSON.stringify({ burnScarYears: stored }));
			const q = loadPrefs(VOCAB);
			check(`${label} loads as ${want}`, q.burnScarYears === want,
			      String(q.burnScarYears));
		}
		// A blob written before this shipped has neither key.
		reset();
		store.set(KEY, JSON.stringify({ opacity: 0.5, watersheds: true }));
		const old = loadPrefs(VOCAB);
		check('an older blob gets the defaults, not undefined',
		      old.burnScars === false && old.burnScarYears === 2,
		      `${old.burnScars},${old.burnScarYears}`);
		check('...without disturbing what it did store', old.watersheds === true);
	}

	// A camera off the globe would send MapLibre somewhere undefined.
	for (const [label, cam] of [
		['longitude out of range', { lng: 999, lat: 37, zoom: 8 }],
		['latitude out of range',  { lng: -122, lat: 99, zoom: 8 }],
		['zoom out of range',      { lng: -122, lat: 37, zoom: 99 }],
		['NaN coordinates',        { lng: NaN, lat: 37, zoom: 8 }],
		// JSON turns NaN/Infinity into null, and Number(null) is 0 — so these
		// are the cases that silently produce a valid-looking 0,0 camera.
		['null longitude',         { lng: null, lat: 37, zoom: 8 }],
		['empty-string zoom',      { lng: -122, lat: 37, zoom: '' }],
		['Infinity zoom',          { lng: -122, lat: 37, zoom: Infinity }],
		['numeric strings',        { lng: '-122', lat: '37', zoom: '8' }],
		['missing fields',         { lng: -122 }]
	]) {
		reset(); store.set(KEY, JSON.stringify({ camera: cam }));
		check(`camera rejected: ${label}`, loadPrefs(VOCAB).camera === null);
	}

	reset();
	savePrefs({ ...DEFAULT_PREFS, activeRadars: ['XSCV', 'XSCV', 'XSCW'] });
	check('duplicate radar ids are collapsed',
	      JSON.stringify(loadPrefs(VOCAB).activeRadars) === JSON.stringify(['XSCV', 'XSCW']));

	// --- 4. storage that is unavailable or throws ------------------------
	reset(); mode = 'throw-get';
	p = loadPrefs(VOCAB);
	check('a throwing getItem still yields defaults', p.composite === DEFAULT_PREFS.composite);
	reset(); mode = 'throw-set';
	let threw = false;
	try { savePrefs({ ...DEFAULT_PREFS }); } catch { threw = true; }
	check('a throwing setItem does not propagate', !threw);
	mode = 'ok';

	// --- 5. legacy migration ---------------------------------------------
	// The pre-consolidation keys must carry over, or upgrading silently
	// resets toggles people had already set.
	reset();
	store.set('sentinel-map-watersheds', 'on');
	store.set('sentinel-map-terrain', 'on');
	store.set('sentinel-layers-open', 'closed');
	p = loadPrefs(VOCAB);
	check('legacy toggles are migrated', p.watersheds === true && p.terrain === true);
	// The panel this key described is gone, and the dock that replaced it
	// keeps its own state under its own key. The old key is still cleared
	// on save, so a browser does not carry it forever.
	check('the retired panel key is not read back',
	      !('panelOpen' in p), JSON.stringify(Object.keys(p).filter((k) => /panel/i.test(k))));
	check('legacy keys not set stay at their default', p.reservoirs === false);

	// The 3D mesh had its own switch before, and it is part of Terrain now.
	for (const [flat, mesh, want] of [[false, true, true], [true, false, true],
		[false, false, false]]) {
		reset();
		savePrefs({ ...DEFAULT_PREFS, terrain: flat, terrain3D: mesh });
		check(`saved terrain ${flat} and 3D ${mesh} give ${want}`,
		      loadPrefs(VOCAB).terrain === want && !('terrain3D' in loadPrefs(VOCAB)));
	}

	// The relief alone used to lie flat under a map seen from above.
	const CAMERA = { lng: -122.4, lat: 37.8, zoom: 8.5, bearing: 12, pitch: 0 };
	const pitchFrom = (saved) => {
		reset();
		savePrefs({ ...DEFAULT_PREFS, camera: CAMERA, ...saved });
		return loadPrefs(VOCAB).camera.pitch;
	};
	check('an older relief-only view is tilted once',
	      pitchFrom({ terrain: true, terrain3D: false }) === TERRAIN_PITCH);
	check('...unless it was tilted already', pitchFrom({ terrain: true, terrain3D: false,
		camera: { ...CAMERA, pitch: 20 } }) === 20);
	check('a flat view that this build saved stays flat', pitchFrom({ terrain: true }) === 0);
	check('...and so does one without the relief', pitchFrom({ terrain3D: false }) === 0);

	for (const [flat, mesh, want] of [[null, 'on', true], ['off', 'on', true], ['on', 'off', true],
		[null, 'off', false]]) {
		reset();
		if (flat) store.set('sentinel-map-terrain', flat);
		store.set('sentinel-map-terrain-3d', mesh);
		check(`the legacy relief ${flat} and 3D ${mesh} keys give ${want}`,
		      loadPrefs(VOCAB).terrain === want);
	}
	reset();
	store.set('sentinel-map-terrain-3d', 'on');
	clearPrefs();
	check('reset clears the 3D key too', loadPrefs(VOCAB).terrain === false);

	reset();
	check('the rivers are off on a first visit', loadPrefs(VOCAB).rivers === false);
	savePrefs({ ...DEFAULT_PREFS, rivers: true });
	check('...and stay on once turned on', loadPrefs(VOCAB).rivers === true);

	// Once a real blob exists it wins; the legacy keys must not override it.
	reset();
	store.set('sentinel-map-watersheds', 'on');
	savePrefs({ ...DEFAULT_PREFS, watersheds: false });
	check('a saved blob takes precedence over legacy keys',
	      loadPrefs(VOCAB).watersheds === false);

	// --- 6. reset really resets ------------------------------------------
	reset();
	store.set('sentinel-map-watersheds', 'on');
	savePrefs({ ...DEFAULT_PREFS, composite: 'qpe_1hr', activeRadars: ['XSCV'], terrain: true });
	let after = clearPrefs();
	check('clear returns defaults', after.composite === DEFAULT_PREFS.composite && after.activeRadars.length === 0);
	p = loadPrefs(VOCAB);
	check('...and a reload after reset is still default', p.composite === DEFAULT_PREFS.composite);
	check('...including legacy keys, so old values cannot come back',
	      p.watersheds === false, String(p.watersheds));

	// --- 7. transient state is deliberately not persisted ----------------
	reset();
	savePrefs({ ...DEFAULT_PREFS, playing: true, stepIdx: 17 });
	p = loadPrefs(VOCAB);
	check('playback state is never restored',
	      p.playing === undefined && p.stepIdx === undefined,
	      JSON.stringify({ playing: p.playing, stepIdx: p.stepIdx }));

	// --- 8. a vocabulary that rejects the default itself -----------------
	//
	// Every default here is AQPI's, and a profile may publish none of them.
	// XQPI's only composite is `composite_ref`, so `comp_ref` is not merely
	// an unknown stored value, it is an unreachable fallback. Returning it
	// anyway is what left the XQPI deployment with a blank picker, a dead scrubber and
	// `product_steps?product_id=comp_ref` 404ing in a loop on v0.12.0, with
	// no overlay on the map at all.
	const XQPI_VOCAB = {
		radars: ['FLOW'],
		composites: ['composite_ref'],
		moments: ['Reflectivity', 'Velocity']
	};

	reset();
	p = loadPrefs(XQPI_VOCAB);
	check('a default outside the vocabulary is not returned',
	      p.composite !== DEFAULT_PREFS.composite, p.composite);
	check('...and what comes back is in the vocabulary',
	      XQPI_VOCAB.composites.includes(p.composite), p.composite);

	reset();
	savePrefs({ ...DEFAULT_PREFS, composite: 'comp_ref' });
	p = loadPrefs(XQPI_VOCAB);
	check('a stored id from another profile is rejected',
	      p.composite === 'composite_ref', p.composite);

	reset();
	savePrefs({ ...DEFAULT_PREFS, composite: 'composite_ref' });
	p = loadPrefs(XQPI_VOCAB);
	check('...while a valid one for this profile survives',
	      p.composite === 'composite_ref', p.composite);

	reset();
	p = loadPrefs(VOCAB);
	check('a vocabulary containing the default still returns it',
	      p.composite === DEFAULT_PREFS.composite, p.composite);

	reset();
	p = loadPrefs({ radars: [], composites: [], moments: [] });
	check('an empty vocabulary falls back to the default rather than nothing',
	      p.composite === DEFAULT_PREFS.composite, String(p.composite));

	// Reset takes the vocabulary too. Without it one click on RESET hands
	// AQPI's defaults back and undoes the correction the caller just made.
	reset();
	savePrefs({ ...DEFAULT_PREFS, composite: 'composite_ref' });
	after = clearPrefs(XQPI_VOCAB);
	check('reset respects the vocabulary rather than reimposing the default',
	      after.composite === 'composite_ref', after.composite);
	after = clearPrefs(VOCAB);
	check('...and still returns the default where that is legal',
	      after.composite === DEFAULT_PREFS.composite, after.composite);
	after = clearPrefs();
	check('...and with no vocabulary is unchanged',
	      after.composite === DEFAULT_PREFS.composite, after.composite);

	// --- per-layer opacity, and the single slider it replaced ------------
	//
	// A blob written before the three sliders existed carries one `opacity`
	// number, which moved the radar overlays and nothing else. Dropping it
	// would silently reset a setting; applying it to all three would repaint
	// the composite and NEXRAD on upgrade.
	console.log('\nthe old single opacity upgrades onto the radars alone:');
	reset();
	store.set(KEY, JSON.stringify({ v: 1, ...DEFAULT_PREFS, opacity: 0.3,
		layerOpacity: undefined }));
	p = loadPrefs(VOCAB);
	check('it becomes the radar opacity', p.layerOpacity.radars === 0.3,
	      String(p.layerOpacity.radars));
	check('the composite keeps its default',
	      p.layerOpacity.composite === DEFAULT_PREFS.layerOpacity.composite,
	      String(p.layerOpacity.composite));
	check('NEXRAD keeps its default',
	      p.layerOpacity.nexrad === DEFAULT_PREFS.layerOpacity.nexrad,
	      String(p.layerOpacity.nexrad));

	reset();
	store.set(KEY, JSON.stringify({ v: 1, ...DEFAULT_PREFS, opacity: 0.3,
		layerOpacity: { radars: 0.9, composite: 'junk', nexrad: 4 } }));
	p = loadPrefs(VOCAB);
	check('a per-layer value set since the upgrade wins',
	      p.layerOpacity.radars === 0.9, String(p.layerOpacity.radars));
	check('a corrupt one falls back to its own layer',
	      p.layerOpacity.composite === DEFAULT_PREFS.layerOpacity.composite,
	      String(p.layerOpacity.composite));
	check('an out-of-range one clamps', p.layerOpacity.nexrad === 1,
	      String(p.layerOpacity.nexrad));
	check('the legacy field is still written, for an older build reading it',
	      typeof p.opacity === 'number', String(p.opacity));

	// --- playback speed ---------------------------------------------------
	//
	// Kept, unlike the playback position and whether it was running. A speed
	// that reaches MapLibre's loop as 0 or NaN is a loop that spins or stops.
	console.log('\nthe playback speed survives, and only if it is legal:');
	reset();
	store.set(KEY, JSON.stringify({ v: 1, ...DEFAULT_PREFS, playSpeed: 2 }));
	check('a legal speed is restored', loadPrefs(VOCAB).playSpeed === 2);
	for (const bad of [0, -1, 3, 'fast', null]) {
		reset();
		store.set(KEY, JSON.stringify({ v: 1, ...DEFAULT_PREFS,
			playSpeed: bad }));
		const got = loadPrefs(VOCAB).playSpeed;
		check(`a stored ${String(bad)} falls back to the default`,
		      got === DEFAULT_PREFS.playSpeed, String(got));
	}
	reset();
	check('a first visit gets the default speed',
	      loadPrefs(VOCAB).playSpeed === DEFAULT_PREFS.playSpeed);
	check('...and a full set of opacities',
	      ['composite', 'radars', 'nexrad']
	        .every((k) => typeof loadPrefs(VOCAB).layerOpacity[k] === 'number'));

	console.log(failures.length
		? `\n${failures.length} FAILED: ${failures.join(', ')}`
		: '\nall map-prefs assertions passed');
	return failures.length ? 1 : 0;
}
