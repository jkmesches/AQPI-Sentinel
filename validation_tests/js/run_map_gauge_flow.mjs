// Bundles $lib/map/gaugeFlow.ts with the esbuild vite ships, then runs the
// assertions against the real module, with a fetch the test controls.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const out = join(mkdtempSync(join(tmpdir(), 'gauge-flow-')), 'gaugeFlow.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/gaugeFlow.ts'), '--bundle', '--format=esm',
   `--alias:$lib=${join(root, 'frontend/src/lib')}`, `--outfile=${out}`],
  { stdio: 'inherit' });

const mod = await import(out);
const { runTests } = await import('./test_map_gauge_flow.mjs');
process.exit(await runTests(mod));
