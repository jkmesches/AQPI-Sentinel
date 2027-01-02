/**
 * Fail the build when a style sheet names a file the build didn't make.
 *
 * Tailwind merges the `@import`s of a style sheet itself and leaves their relative
 * links alone, so Vite never sees the files behind them. The page then asks for a
 * font that isn't there, and only a 404 in the browser says so.
 *
 * Usage: node scripts/check-css-assets.mjs BUILD_FOLDER
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const LINK = /url\(\s*(['"]?)([^'")]+)\1\s*\)/g;
/** An inline picture, another site, or a reference inside the page. */
const ELSEWHERE = /^(?:[a-z][a-z0-9+.-]*:|\/\/|#)/i;

/**
 * List the links in a build's style sheets that lead to no file.
 *
 * @param {string} folder The folder the site is served from.
 * @returns {{sheets: number, missing: string[]}} How many style sheets there are,
 *   and `sheet: link` for each dead link.
 */
export function deadLinks(folder) {
	const sheets = readdirSync(folder, { recursive: true }).filter((f) => f.endsWith('.css'));
	const missing = sheets.flatMap((sheet) => {
		const links = [...readFileSync(join(folder, sheet), 'utf8').matchAll(LINK)]
			.map((match) => match[2].trim())
			.filter((link) => !ELSEWHERE.test(link));
		return [...new Set(links)].filter((link) => {
			const path = decodeURIComponent(link.replace(/[?#].*$/, ''));
			const from = path.startsWith('/') ? folder : dirname(join(folder, sheet));
			return !existsSync(join(from, path));
		}).map((link) => `${sheet}: ${link}`);
	});
	return { sheets: sheets.length, missing };
}

if (process.argv[1] && import.meta.url === pathToFileURL(resolve(process.argv[1])).href) {
	const folder = process.argv[2];
	if (!folder) {
		console.error('usage: node scripts/check-css-assets.mjs BUILD_FOLDER');
		process.exit(2);
	}
	const { sheets, missing } = deadLinks(folder);
	if (sheets === 0) console.error(`No style sheet in ${folder}`);
	for (const link of missing) console.error(`The build has no file for ${link}`);
	process.exit(sheets === 0 || missing.length > 0 ? 1 : 0);
}
