/**
 * FAQ answers for a deployment that reads the archive and not radarca.
 *
 * Only the answers that differ are here, by question id, and the others come
 * from faq.ts. A question is never added or dropped, so the jump list and the
 * docs page agree with both versions.
 */
import { FAQ, type FaqBlock, type FaqItem } from './faq';

// The answers are prose, one paragraph per line as in faq.ts, so the limit on a
// code line's length doesn't apply to them.
const ARCHIVE_ANSWERS: Readonly<Record<string, FaqBlock[]>> = {
	'what-we-watch': [
		{ kind: 'p', text: 'It watches the files that the radars and the processing write, which it reads from the archive over a read-only mount. It checks that the radars deliver, that the products are published on time, and that the pictures look right.' },
		{ kind: 'p', text: 'It also watches its own host, its network, and the web servers this deployment uses. Those checks don\'t decide whether a radar or a product is healthy.' },
		{ kind: 'note', text: 'Sentinel doesn\'t see inside the processing. "XSWR is not reporting" means that no new file from it reached a named folder. It says nothing about the radar\'s hardware.' }
	],
	'data-sources': [
		{ kind: 'p', text: 'It comes from files in the archive:' },
		{
			kind: 'table',
			head: ['Source', 'What we take from it'],
			rows: [
				['The product folders', 'Whether each product is produced on time'],
				['The radars\' dated folders', 'Whether each radar\'s scans are arriving'],
				['The composite\'s input folder', 'Whether each radar is staged where the composite reads it'],
				['The composite\'s own output', 'Which radars contributed to each composite']
			]
		},
		{ kind: 'p', text: 'Scan times come from the data or the file names (e.g., `..._20260826-0049.png`), so the age of a scan is measured. A deployment without one of these folders runs without the checks that need it.' }
	],
	cadence: [
		{ kind: 'p', text: 'The checks run on schedules from 30 seconds (the internet connection) to 1 hour (certificates and slow products). Most radar and product checks run once every minute or two.' },
		{ kind: 'p', text: 'The radar and product checks read mounted files and send no requests to a web server. If they are a problem for the storage, tell us, because the schedules are settings.' }
	],
	stages: [
		{
			kind: 'table',
			head: ['Stage', 'Name', 'Question it answers'],
			rows: [
				['L0', 'Connectivity', 'Is the internet up, does DNS resolve, and do the web servers we use answer?'],
				['LB1', 'Backend Products', 'Is each product being produced on time?'],
				['LB2', 'Backend Radar Arrival', 'Is each radar\'s data arriving on disk?'],
				['LB3', 'Backend Processing', 'Is each radar reaching the composite?'],
				['L4', 'Image Quality', 'Do the pictures look plausible?'],
				['SRV', 'Servers', 'Is each server reporting, and does it have disk space? The names and readings need a login.']
			]
		},
		{ kind: 'p', text: 'LB3 covers the gap between arrival and publication. A radar can arrive on disk and a product can be published on time while the product is computed from fewer radars than it should be. LB3 names the missing ones.' },
		{ kind: 'p', text: 'An image check depends on the check of its radar or product. When no new picture arrives, the arrival check reports it, and the image check is skipped.' }
	],
	'radar-down': [
		{ kind: 'p', text: 'Sentinel looks for the radar\'s newest volume in the archive and compares its age with a limit for that radar. Past the limit, the radar is reported as not delivering.' },
		{ kind: 'p', text: 'If the folder can\'t be read, the result is an `error`, because then we don\'t know whether the radar is delivering.' }
	],
	'image-pipeline': [
		{
			kind: 'table',
			head: ['Step', 'What happens'],
			rows: [
				['1. Resolve', 'Find the newest picture of the radar or the product in the archive.'],
				['2. Read', 'Read it, unless it is the same file as in the last run.'],
				['3. Archive', 'Store it under its SHA-256 hash, so identical pictures are stored once.'],
				['4. Tier 1', 'Measure its coverage, intensity, structure, and perceptual hash.'],
				['5. Tier 2', 'Run the detectors on those pixels.'],
				['6. Compare', 'Compare its hash with the last run to catch a stuck feed.'],
				['7. Verdict', 'Take the worst result. A result that isn\'t on the OK list gives a `warn`.']
			]
		},
		{ kind: 'p', text: 'Tier 1 records what the picture is and has no thresholds. Tier 2 decides whether that is a problem. When a threshold turns out to be wrong, the judgment can be repeated on the stored measurements.' },
		{ kind: 'note', text: 'Image checks give a `warn` and never a `fail`. Sentinel can\'t tell an artifact from unusual weather, so a strange picture is a reason to look at it.' }
	],
	'daily-report': [
		{ kind: 'p', text: 'The dashboard shows what is true now. The daily report shows what happened over a day, and how much of it we could see.' },
		{ kind: 'p', text: 'The report has a row per radar and product with the availability, the time it was offline or degraded, the outages, and the short interruptions. The conclusive share at the bottom is the part of the day when Sentinel could form an opinion. If it is 93%, the other 7% is unknown.' },
		{ kind: 'p', text: 'A radar or product can be left out of the report under Admin → Daily report, such as a radar that is offline for a season.' }
	]
};

/**
 * The questions and answers for this deployment.
 *
 * @param hasRadarca Whether it reads radarca.
 * @returns The same questions either way, in the same order.
 */
export function faqFor(hasRadarca: boolean): FaqItem[] {
	if (hasRadarca) return FAQ;
	return FAQ.map((f) => ({ ...f, blocks: ARCHIVE_ANSWERS[f.id] ?? f.blocks }));
}
