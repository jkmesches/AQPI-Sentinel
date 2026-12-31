// Compiles $lib/servers.ts and $lib/vitalsChart.ts with the esbuild that ships with vite, then
// runs the assertions against those modules.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'servers-'));
const lib = join(root, 'frontend/src/lib');
const load = (name) => {
  const out = join(dir, `${name}.mjs`);
  execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
    [join(lib, `${name}.ts`), '--bundle', '--format=esm', `--alias:$lib=${lib}`,
      '--log-level=error', `--outfile=${out}`],
    { stdio: 'inherit' });
  return import(out);
};

const [servers, chart] = await Promise.all([load('servers'), load('vitalsChart')]);
const { runTests } = await import('./test_servers.mjs');
const code = await runTests(servers, chart);
rmSync(dir, { recursive: true });
process.exit(code);
