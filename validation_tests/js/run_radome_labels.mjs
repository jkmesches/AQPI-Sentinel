// The names the dashboard gives Radome's ten checks.
//
// Run:  node validation_tests/js/run_radome_labels.mjs
//
// Compiles $lib/format.ts with the esbuild vite ships and runs prettyCheckLabel
// on the real ids. The generic layer0. branch would name all ten "Radome" from
// their shared target, so the dedicated branch must come first. The aspect
// words match backend/check_labels.py, which test_radome_status.py pins.
import { execFileSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const out = join(mkdtempSync(join(tmpdir(), 'radome-labels-')), 'format.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/format.ts'),
   '--format=esm', `--outfile=${out}`, '--bundle'],
  { stdio: 'inherit', timeout: 60_000 });

const { prettyCheckLabel } = await import(out);
const failures = [];
const check = (label, cond, detail = '') => {
  console.log(`  ${cond ? 'ok  ' : 'FAIL'}  ${label}${detail ? `  — ${detail}` : ''}`);
  if (!cond) failures.push(label);
};

const want = {
  reach: 'health endpoint',
  status: 'status document',
  storage: 'data storage',
  db: 'database',
  catalog: 'catalog',
  mail: 'mail',
  backups: 'backups',
  disk: 'disk',
  logins: 'sign-ins',
  downloads: 'downloads'
};

console.log('each Radome check names its aspect:');
for (const [aspect, words] of Object.entries(want)) {
  const got = prettyCheckLabel(`layer0.radome.${aspect}`, 'radome');
  check(`layer0.radome.${aspect}`, got === `Radome · ${words}`, got);
}
const labels = Object.keys(want).map((a) => prettyCheckLabel(`layer0.radome.${a}`, 'radome'));
check('the ten labels are distinct', new Set(labels).size === 10, labels.join(' | '));
const extra = prettyCheckLabel('layer0.radome.queue_depth', 'radome');
check('an aspect outside the table keeps its own words', extra === 'Radome · queue depth', extra);
check('the other layer0 labels are unchanged',
  prettyCheckLabel('layer0.net.dns', 'dns') === 'Sentinel DNS');

if (failures.length) {
  console.log(`\n${failures.length} FAILED: ${failures.join(', ')}`);
  process.exit(1);
}
console.log('\nall Radome label assertions passed');
