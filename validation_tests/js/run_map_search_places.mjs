// Bundles $lib/map/searchPlaces.ts, damPopup.ts, search.ts, and burnScars.ts
// with the esbuild vite ships, then runs the assertions against the real
// modules and the data files the map serves.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'places-'));
const load = (name) => {
  const out = join(dir, `${name}.mjs`);
  execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
    [join(root, 'frontend/src/lib/map', `${name}.ts`), '--bundle', '--format=esm',
     `--alias:$lib=${join(root, 'frontend/src/lib')}`, `--outfile=${out}`],
    { stdio: 'inherit' });
  return import(out);
};

const { runTests } = await import('./test_map_search_places.mjs');
const modules = {
  places: await load('searchPlaces'), dams: await load('damPopup'), search: await load('search'),
  scars: await load('burnScars'), data: join(root, 'frontend/static/data')
};
rmSync(dir, { recursive: true });
process.exit(await runTests(modules));
