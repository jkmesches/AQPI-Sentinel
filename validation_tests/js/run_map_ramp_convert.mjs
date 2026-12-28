// Bundles $lib/map/ramps/convert.ts with the invert, legend and readout code
// that uses its result, then runs the assertions over the shipped ramps.
//
// One bundle, because invert caches per ramp object and the converted ramp
// has to go through the same copy the console uses.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const lib = join(root, 'frontend/src/lib');
const out = join(mkdtempSync(join(tmpdir(), 'convert-')), 'convert.mjs');
const entry = ['ramps/convert', 'ramps/registry', 'ramps/invert', 'readout']
  .map((m) => `export * from '$lib/map/${m}';`)
  .concat("export { barLayout, fractionFor, legendTicks } from '$lib/map/ramps/legend';")
  .join('\n');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  ['--bundle', '--format=esm', '--loader:.json=json', '--loader=ts',
   `--alias:$lib=${lib}`, `--outfile=${out}`],
  { input: entry, cwd: lib, stdio: ['pipe', 'inherit', 'inherit'] });

const mod = await import(out);
const { runTests } = await import('./test_map_ramp_convert.mjs');
process.exit(runTests(mod));
