// Compiles $lib/timelineRefresh.ts and $lib/api.ts with the esbuild that ships
// with vite, then runs the assertions against those modules.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'tr-'));
const lib = join(root, 'frontend/src/lib');
const load = (name) => {
  const out = join(dir, `${name}.mjs`);
  execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
    [join(lib, `${name}.ts`), '--bundle', '--format=esm', `--alias:$lib=${lib}`,
      '--define:import.meta.env={}', '--log-level=error', `--outfile=${out}`],
    { stdio: 'inherit' });
  return import(out);
};

const [refresh, { api }] = await Promise.all([load('timelineRefresh'), load('api')]);
const { runTests } = await import('./test_timeline_refresh.mjs');
const code = await runTests(refresh, api);
rmSync(dir, { recursive: true });
process.exit(code);
