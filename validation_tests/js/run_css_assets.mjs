// Runs the build's style sheet check against small made-up builds.
import { resolve } from 'node:path';

import { runTests } from './test_css_assets.mjs';

const script = resolve(
  new URL('../../frontend/scripts/check-css-assets.mjs', import.meta.url).pathname);
process.exit(await runTests(script));
