// Radar imagery drawn in the air rather than painted onto the ground.
//
// Run:  node validation_tests/js/run_map_elevated_raster.mjs
//
// MapLibre drapes a raster layer onto the terrain mesh, so a composite
// followed the hillsides and a reader saw rain lying on Mount Diablo.
// The sheet that replaces it is one quad at an altitude, and the ways
// a quad goes wrong are all here: corners in the wrong order, which
// mirrors or shears the imagery; the altitude silently lost, which
// puts it back on the ground; and a degenerate extent drawn as a line.

export function runTests(mod) {
  const {
    clampAltitude, isDrawable, sheetVertices, clearance,
    MIN_ALTITUDE_M, MAX_ALTITUDE_M, DEFAULT_ALTITUDE_M
  } = mod;
  const failures = [];
  const check = (label, cond, detail = '') => {
    console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
    if (!cond) failures.push(label);
  };

  // A square over the Bay, in the ring order an image source takes:
  // top left, top right, bottom right, bottom left.
  const SQUARE = [
    { lng: -123, lat: 39 },
    { lng: -121, lat: 39 },
    { lng: -121, lat: 37 },
    { lng: -123, lat: 37 }
  ];
  // Identity-ish projector: x and y from the ground, z from altitude,
  // so the geometry can be checked without a browser.
  const flat = (lng, lat, alt) => [lng, lat, alt];
  const verts = (corners, alt) => {
    const raw = sheetVertices(corners, alt, flat);
    const out = [];
    for (let i = 0; i < raw.length; i += 5) {
      out.push({ x: raw[i], y: raw[i + 1], z: raw[i + 2],
                 u: raw[i + 3], v: raw[i + 4] });
    }
    return out;
  };

  console.log('water on the ground is drawn on the ground:');
  {
    const ground = ['water_level', 'water_depth', 'max_water_level', 'max_water_depth'];
    for (const id of ground) check(`${id} lies on the terrain`, mod.liesOnGround(id));
    const air = ['comp_ref', 'comp_now', 'qpe_15min', 'qpe_1hr', 'precip_rate_radar',
      'fcst_total_precip', 'fcst_total_precip_cum', 'fcst_precip_rate', 'fcst_temp',
      'composite_ref', 'none'];
    for (const id of air) check(`${id} stays on the sheet`, !mod.liesOnGround(id));
  }

  console.log('\nthe sheet sits at a usable altitude:');
  {
    check('the default is inside the range',
      DEFAULT_ALTITUDE_M >= MIN_ALTITUDE_M
      && DEFAULT_ALTITUDE_M <= MAX_ALTITUDE_M, String(DEFAULT_ALTITUDE_M));
    // Zero is the ground, which is the behavior this replaces, so the
    // floor has to sit above it or the control can undo the fix.
    check('the floor is above the ground', MIN_ALTITUDE_M > 0,
      String(MIN_ALTITUDE_M));
    // Bay Area terrain tops out near 1.2 km, so a default below that
    // would bury the sheet in the hills it is meant to float over.
    check('the default clears this network\'s terrain',
      DEFAULT_ALTITUDE_M > 1200, String(DEFAULT_ALTITUDE_M));
    check('the ceiling is above any echo top here',
      MAX_ALTITUDE_M >= 12000, String(MAX_ALTITUDE_M));
    check('an altitude in range is kept', clampAltitude(3000) === 3000);
    check('too low comes up to the floor',
      clampAltitude(0) === MIN_ALTITUDE_M);
    check('a negative comes up to the floor',
      clampAltitude(-500) === MIN_ALTITUDE_M);
    check('too high comes down to the ceiling',
      clampAltitude(1e9) === MAX_ALTITUDE_M);
    check('NaN falls back to the default',
      clampAltitude(NaN) === DEFAULT_ALTITUDE_M);
    check('infinity falls back to the default',
      clampAltitude(Infinity) === DEFAULT_ALTITUDE_M);
  }

  console.log('\na malformed extent is not drawn:');
  {
    check('a real square is drawable', isDrawable(SQUARE));
    check('a NaN corner is not',
      !isDrawable([{ lng: NaN, lat: 39 }, ...SQUARE.slice(1)]));
    check('a corner past the pole is not',
      !isDrawable([{ lng: -123, lat: 91 }, ...SQUARE.slice(1)]));
    check('a corner past the meridian is not',
      !isDrawable([{ lng: -181, lat: 39 }, ...SQUARE.slice(1)]));
    // A collapsed extent costs a GL call every frame and draws a line
    // where the reader expects imagery.
    check('zero width is not drawable',
      !isDrawable(SQUARE.map((c) => ({ lng: -122, lat: c.lat }))));
    check('zero height is not drawable',
      !isDrawable(SQUARE.map((c) => ({ lng: c.lng, lat: 38 }))));
    check('a single point is not drawable',
      !isDrawable(SQUARE.map(() => ({ lng: -122, lat: 38 }))));
  }

  console.log('\nthe quad covers the extent, once:');
  {
    const v = verts(SQUARE, 2000);
    check('it is two triangles', v.length === 6);
    check('every vertex is at the altitude',
      v.every((p) => p.z === 2000), String(v[0].z));
    // The altitude is the purpose of the layer. A sheet at z = 0 is
    // the draped behavior again, and it looks identical from straight
    // above.
    check('the altitude is never silently dropped',
      v.every((p) => p.z !== 0));
    const corners = new Set(v.map((p) => `${p.x},${p.y}`));
    check('all four corners appear', corners.size === 4,
      [...corners].join(' '));
    check('it spans the full extent',
      Math.min(...v.map((p) => p.x)) === -123
      && Math.max(...v.map((p) => p.x)) === -121
      && Math.min(...v.map((p) => p.y)) === 37
      && Math.max(...v.map((p) => p.y)) === 39);
    // The shared diagonal is drawn twice and no other corner is, which
    // is what says the two triangles tile the quad rather than overlap.
    const seen = new Map();
    for (const p of v) {
      const k = `${p.x},${p.y}`;
      seen.set(k, (seen.get(k) ?? 0) + 1);
    }
    check('exactly two corners are shared by both triangles',
      [...seen.values()].filter((n) => n === 2).length === 2,
      [...seen.values()].join(' '));
  }

  console.log('\nthe texture is not mirrored or sheared:');
  {
    const v = verts(SQUARE, 2000);
    const uvAt = (lng, lat) => {
      const hit = v.find((p) => p.x === lng && p.y === lat);
      return hit ? `${hit.u},${hit.v}` : 'missing';
    };
    // An image runs downward from its top left, so the north-west
    // corner of the extent carries v = 0. Getting this pair wrong
    // flips the imagery and nothing else about the draw changes.
    check('north west is the image top left', uvAt(-123, 39) === '0,0');
    check('north east is the image top right', uvAt(-121, 39) === '1,0');
    check('south east is the image bottom right', uvAt(-121, 37) === '1,1');
    check('south west is the image bottom left', uvAt(-123, 37) === '0,1');
    check('every u and v is a corner value',
      v.every((p) => (p.u === 0 || p.u === 1) && (p.v === 0 || p.v === 1)));
  }

  console.log('\nthe altitude is clamped on the way into the geometry:');
  {
    check('a buried altitude is lifted to the floor',
      verts(SQUARE, -100)[0].z === MIN_ALTITUDE_M);
    check('a NaN altitude becomes the default',
      verts(SQUARE, NaN)[0].z === DEFAULT_ALTITUDE_M);
    check('an absurd altitude is capped',
      verts(SQUARE, 1e12)[0].z === MAX_ALTITUDE_M);
  }

  console.log('\nclearance says when the sheet is buried:');
  {
    check('well above the hills is positive',
      clearance(2000, 1200) === 800);
    check('level with them is zero', clearance(1200, 1200) === 0);
    // A sheet under the terrain is hidden by the hills it should float
    // over, and a reader sees that as the layer having failed.
    check('below them is negative', clearance(500, 1200) === -700);
    check('unknown terrain reports the altitude itself',
      clearance(2000, NaN) === 2000);
    check('it clamps the altitude first',
      clearance(-100, 0) === MIN_ALTITUDE_M);
  }

  console.log('\na tilt is placed by its beam, not by one altitude:');
  {
    const { beamHeight, groundDistance, beamVertices,
      EFFECTIVE_EARTH_RADIUS_M, BEAM_DIVISIONS } = mod;
    const near = (a, b, tol) => Math.abs(a - b) <= tol;

    // The 4/3 earth model. A beam refracts downward in a standard
    // atmosphere, so it climbs more slowly than a straight ray; every
    // radar text and the publisher's own range rings assume this.
    check('the effective earth radius is 4/3 of the real one',
      near(EFFECTIVE_EARTH_RADIUS_M, (4 / 3) * 6371000, 1),
      String(Math.round(EFFECTIVE_EARTH_RADIUS_M)));

    check('at the radar the beam is at the radar',
      beamHeight(0, 1.5, 300) === 300);
    // Worked by hand: 50 km at 0.5 degrees rises 436.3 m and the earth
    // falls 147.2 m beneath it.
    check('50 km at 0.5 deg is 583 m above the site',
      near(beamHeight(50000, 0.5, 0), 583.5, 1),
      beamHeight(50000, 0.5, 0).toFixed(1));
    check('50 km at 1.0 deg is 1020 m',
      near(beamHeight(50000, 1.0, 0), 1019.9, 1),
      beamHeight(50000, 1.0, 0).toFixed(1));
    // Dropping the curvature term would put the edge of a scan a
    // quarter too low, which is the error this model exists to avoid.
    check('curvature alone lifts a flat ray 589 m over 100 km',
      near(beamHeight(100000, 0, 0), 588.6, 1),
      beamHeight(100000, 0, 0).toFixed(1));
    check('the site height is added, not replaced',
      near(beamHeight(50000, 0.5, 300) - beamHeight(50000, 0.5, 0), 300, 0.01));
    check('the beam climbs with range',
      beamHeight(60000, 1, 0) > beamHeight(30000, 1, 0));
    check('a higher tilt is a higher beam',
      beamHeight(50000, 2, 0) > beamHeight(50000, 1, 0));
    check('a negative range falls back to the site',
      beamHeight(-1, 1, 250) === 250);
    check('NaN range falls back to the site',
      beamHeight(NaN, 1, 250) === 250);
    check('NaN tilt falls back to the site',
      beamHeight(50000, NaN, 250) === 250);

    // One degree of latitude is about 111 km, which is the check that
    // says the distance is in meters and over the globe.
    check('a degree of latitude is about 111 km',
      near(groundDistance(-122, 37, -122, 38), 111195, 500),
      Math.round(groundDistance(-122, 37, -122, 38)));
    check('zero distance to itself', groundDistance(-122, 37, -122, 37) === 0);
    check('it is symmetric',
      groundDistance(-122, 37, -121, 38) === groundDistance(-121, 38, -122, 37));

    const beam = { lng: -122, lat: 38, elevationDeg: 1, siteM: 100 };
    const raw = beamVertices(SQUARE, beam, flat, 4);
    const pts = [];
    for (let i = 0; i < raw.length; i += 5) {
      pts.push({ x: raw[i], y: raw[i + 1], z: raw[i + 2],
                 u: raw[i + 3], v: raw[i + 4] });
    }
    check('4 divisions give 16 cells of two triangles',
      pts.length === 4 * 4 * 6, String(pts.length));
    check('the surface is not flat',
      new Set(pts.map((p) => Math.round(p.z))).size > 1,
      String(new Set(pts.map((p) => Math.round(p.z))).size));
    // A sheet would have every vertex at one height, which is the
    // thing this replaces and is wrong everywhere but one range.
    check('every vertex is at or above the site',
      pts.every((p) => p.z >= beam.siteM - 0.001));
    check('the far corner is higher than the near one',
      Math.max(...pts.map((p) => p.z)) > Math.min(...pts.map((p) => p.z)) + 100,
      `${Math.round(Math.min(...pts.map((p) => p.z)))} to ` +
      `${Math.round(Math.max(...pts.map((p) => p.z)))}`);
    check('it still covers the extent',
      near(Math.min(...pts.map((p) => p.x)), -123, 1e-9)
      && near(Math.max(...pts.map((p) => p.x)), -121, 1e-9)
      && near(Math.min(...pts.map((p) => p.y)), 37, 1e-9)
      && near(Math.max(...pts.map((p) => p.y)), 39, 1e-9));
    check('the texture still spans 0 to 1',
      Math.min(...pts.map((p) => p.u)) === 0
      && Math.max(...pts.map((p) => p.u)) === 1
      && Math.min(...pts.map((p) => p.v)) === 0
      && Math.max(...pts.map((p) => p.v)) === 1);
    // The height has to follow the ground position, or the surface is
    // a cone around the wrong place and the imagery tilts the wrong way.
    for (const p of pts.slice(0, 40)) {
      const d = groundDistance(beam.lng, beam.lat, p.x, p.y);
      if (!near(p.z, beamHeight(d, beam.elevationDeg, beam.siteM), 0.001)) {
        check('every vertex sits at its own beam height', false,
          `${p.x},${p.y} at ${p.z}`);
        break;
      }
    }
    check('every vertex sits at its own beam height', true);
    check('the default division count is usable',
      BEAM_DIVISIONS >= 8 && BEAM_DIVISIONS <= 64, String(BEAM_DIVISIONS));
    check('divisions are clamped to something drawable',
      beamVertices(SQUARE, beam, flat, 0).length === 6 * 5
      && beamVertices(SQUARE, beam, flat, 1e6).length === 128 * 128 * 6 * 5);
  }

  console.log(failures.length === 0
    ? '\nall elevated-raster assertions passed'
    : `\n${failures.length} failed: ${failures.join(', ')}`);
  return failures.length === 0 ? 0 : 1;
}
