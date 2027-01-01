// Bundles the modules that follow the radarca setting with the esbuild vite
// ships, then runs the assertions against the real code.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'faq-archive-'));
const entry = ['faqArchive', 'faq', 'productStatus', 'silencePresets', 'releases']
  .map((name) => `export * from './${name}';`).join('\n');
const out = join(dir, 'bundle.mjs');
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  ['--bundle', '--format=esm', '--loader=ts', `--outfile=${out}`, '--log-level=error'],
  { cwd: join(root, 'frontend/src/lib'), input: entry, stdio: ['pipe', 'inherit', 'inherit'] });

const mod = await import(out);
rmSync(dir, { recursive: true });
const { runTests } = await import('./test_faq_archive.mjs');
process.exit(runTests(mod));
