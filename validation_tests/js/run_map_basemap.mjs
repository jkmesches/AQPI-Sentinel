// Compiles $lib/map/basemap.ts with the esbuild vite ships, then runs the
// assertions against the real module.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'basemap-'));
const out = join(dir, 'basemap.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/basemap.ts'), '--format=esm', `--outfile=${out}`],
  { stdio: 'inherit' });

const mod = await import(out);
rmSync(dir, { recursive: true });
const { runTests } = await import('./test_map_basemap.mjs');
process.exit(runTests(mod));
