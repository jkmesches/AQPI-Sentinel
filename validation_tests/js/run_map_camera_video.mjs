// Bundles $lib/map/cameraVideo.ts with the esbuild vite ships, then runs the
// assertions against it, with a player, a page, and timers the test controls.
// hls.js is replaced by a stand-in that notes what it is given.
import { execFileSync } from 'node:child_process';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

const STAND_IN = `
export default class Hls {
  static Events = { ERROR: 'error' };
  static isSupported() { return globalThis.fakeHls.supported; }
  constructor(config) {
    this.config = config;
    this.destroyed = 0;
    globalThis.fakeHls.made.push(this);
  }
  on(type, listener) { this.tell = (t, data) => { if (t === type) listener(t, data); }; }
  loadSource(url) { this.url = url; }
  attachMedia(video) { this.video = video; }
  destroy() { this.destroyed += 1; }
}
`;

const root = resolve(new URL('../..', import.meta.url).pathname);
const dir = mkdtempSync(join(tmpdir(), 'camera-video-'));
const out = join(dir, 'cameraVideo.mjs');
writeFileSync(join(dir, 'hls.mjs'), STAND_IN);
execFileSync(join(root, 'frontend/node_modules/.bin/esbuild'),
  [join(root, 'frontend/src/lib/map/cameraVideo.ts'), '--bundle', '--format=esm',
   `--alias:hls.js/light=${join(dir, 'hls.mjs')}`, `--outfile=${out}`], { stdio: 'inherit' });

const mod = await import(out);
const { runTests } = await import('./test_map_camera_video.mjs');
process.exit(await runTests(mod));
