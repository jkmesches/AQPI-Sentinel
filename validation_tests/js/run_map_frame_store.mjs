// Compiles $lib/map/frameStore.ts with the esbuild vite ships, then runs the
// assertions against the real module the map loads its frames through.
//
// Transpile-only: the module imports nothing.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const out = join(mkdtempSync(join(tmpdir(), 'frame-store-')), 'frameStore.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/frameStore.ts'), '--format=esm', `--outfile=${out}`],
  { stdio: 'inherit' });

const mod = await import(out);
const { runTests } = await import('./test_map_frame_store.mjs');
process.exit(await runTests(mod));
