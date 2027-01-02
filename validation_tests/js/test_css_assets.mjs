/** The check that fails a build whose style sheets name files it didn't make. */
import { spawnSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';

const SHEET = '_app/assets/0.css';

/** Make a build of these files, run the check on it, and give its exit code and errors. */
function checkBuild(script, files) {
  const folder = mkdtempSync(join(tmpdir(), 'css-assets-'));
  try {
    for (const [name, text] of Object.entries(files)) {
      mkdirSync(dirname(join(folder, name)), { recursive: true });
      writeFileSync(join(folder, name), text);
    }
    const { status, stderr } = spawnSync(process.execPath, [script, folder],
      { encoding: 'utf8', timeout: 20_000 });
    return { status, stderr };
  } finally {
    rmSync(folder, { recursive: true });
  }
}

export async function runTests(script) {
  let failures = 0;
  const check = (what, ok, detail = '') => {
    console.log(`  ${ok ? 'PASS' : 'FAIL'}  ${what}${ok || !detail ? '' : `  (${detail})`}`);
    if (!ok) failures += 1;
  };

  console.log('\nthe links of a built style sheet:');
  const font = '@font-face { src: url(./files/a.woff2) format("woff2"); }';
  const dead = checkBuild(script, { [SHEET]: font });
  check('a font the build left out fails it', dead.status === 1, `exit ${dead.status}`);
  check('...and is named', dead.stderr.includes('./files/a.woff2'), dead.stderr);
  for (const [what, css, name] of [
    ['a font that is there', font, '_app/assets/files/a.woff2'],
    ['a quoted link with a version', 'a { src: url("./b.woff2?v=1#x"); }', '_app/assets/b.woff2'],
    ['a link from the top of the site', 'a { src: url(/fonts/c.woff2); }', 'fonts/c.woff2']
  ]) {
    const { status, stderr } = checkBuild(script, { [SHEET]: css, [name]: 'x' });
    check(`${what} passes`, status === 0, stderr);
  }
  const others = 'a { b: url(data:image/png;base64,AA==); c: url(#clip);'
    + ' d: url(https://example.com/e.png); }';
  check('inline pictures, page references, and other sites pass',
    checkBuild(script, { [SHEET]: others }).status === 0);
  check('a folder without a style sheet fails', checkBuild(script, { 'a.txt': '' }).status === 1);

  const pkg = JSON.parse(readFileSync(join(dirname(script), '../package.json'), 'utf8'));
  check('each build runs the check', pkg.scripts.build.includes('check-css-assets.mjs'));

  console.log(failures ? `\n${failures} failed` : '\nall passed');
  return failures ? 1 : 0;
}
