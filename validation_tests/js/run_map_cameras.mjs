// Bundles the camera modules with the esbuild vite ships, then runs the
// assertions against them, with a fetch, a clock, and a popup the test controls.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'cameras-'));
const build = async (name, file) => {
  const out = join(dir, `${name}.mjs`);
  execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
    [join(root, 'frontend/src/lib/map', file), '--bundle', '--format=esm',
     '--external:hls.js/light',
     `--alias:$lib=${join(root, 'frontend/src/lib')}`, `--outfile=${out}`],
    { stdio: 'inherit' });
  return import(out);
};

const cameras = await build('cameras', 'cameras.ts');
const picture = await build('picture', 'cameraPicture.ts');
const feed = await build('feed', 'cameraFeed.ts');
const ages = await build('ages', 'cameraAges.ts');
const layer = await build('layer', 'layers/cameras.ts');
const list = JSON.parse(
  readFileSync(join(root, 'frontend/static/data/cameras-aqpi.json'), 'utf8'));
const { runTests } = await import('./test_map_cameras.mjs');
process.exit(await runTests({ cameras, picture, feed, ages, layer, list }));
