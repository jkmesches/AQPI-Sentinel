// Bundles $lib/map/flowClass.ts with the esbuild vite ships, then runs the
// assertions against the real module the map, its key, and the popup use.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const out = join(mkdtempSync(join(tmpdir(), 'flow-class-')), 'flowClass.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/flowClass.ts'), '--bundle', '--format=esm',
   `--outfile=${out}`], { stdio: 'inherit' });

const mod = await import(out);
const { runTests } = await import('./test_map_flow_class.mjs');
process.exit(runTests(mod));
