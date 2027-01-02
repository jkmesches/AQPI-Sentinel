// Bundles $lib/map/browserFrames.ts with the esbuild vite ships, with a stand-in
// for MapLibre, then runs the assertions against the module the map uses.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'browser-frames-'));
const out = join(dir, 'browserFrames.mjs');
const maplibre = join(dir, 'maplibre.mjs');
writeFileSync(maplibre, `export default {
  addProtocol: (scheme, handler) => { globalThis.__protocol = { scheme, handler }; },
  setMaxParallelImageRequests: () => {}
};`);
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/browserFrames.ts'), '--bundle', '--format=esm',
    `--alias:maplibre-gl=${maplibre}`, `--outfile=${out}`],
  { stdio: 'inherit' });

globalThis.window ??= { matchMedia: () => ({ matches: false }) };
const mod = await import(out);
const { runTests } = await import('./test_map_browser_frames.mjs');
process.exit(await runTests(mod));
