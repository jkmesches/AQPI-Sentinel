/**
 * FAQ content for the in-app page at /faq.
 *
 * It is data rather than markup, so `validation_tests/test_faq_parity.py` can
 * check that the questions match `docs/04-faq.md`. The answers may be worded
 * differently there, since the docs page is longer, but a correction of a fact
 * must be made in both, and in faqArchive.ts where that replaces the answer.
 *
 * The answers are prose, one paragraph per line, so the limit on a code line's
 * length doesn't apply to them.
 */

export type FaqBlock =
	| { kind: 'p'; text: string }
	| { kind: 'table'; head: string[]; rows: string[][] }
	| { kind: 'note'; text: string };

export interface FaqItem {
	id: string;
	q: string;
	blocks: FaqBlock[];
}

export const FAQ: FaqItem[] = [
	{
		id: 'what-we-watch',
		q: 'What is Sentinel actually watching?',
		blocks: [
			{ kind: 'p', text: 'It watches the same radars and products in two independent ways. The **display tier** is the public radarca service, which Sentinel reads as a browser would. The **backend tier** is the files that the radars and the processing write, which Sentinel reads from the archive over a read-only mount.' },
			{ kind: 'p', text: 'The `L*` stages ask radarca, and the `LB*` stages read the files. When the two disagree, the data usually exists and radarca isn\'t showing it. A deployment without the mount has only the display tier.' },
			{ kind: 'note', text: 'Neither tier sees inside the processing. "XSWR is not reporting" means that no new data from it reached radarca or a named folder. It says nothing about the radar\'s hardware.' }
		]
	},
	{
		id: 'data-sources',
		q: 'Where does the data come from?',
		blocks: [
			{ kind: 'p', text: 'The display tier reads five public endpoints:' },
			{
				kind: 'table',
				head: ['Endpoint', 'What we take from it'],
				rows: [
					['/api/radar-status/', 'The status radarca declares for each radar (UP or DOWN)'],
					['/api/xbandRadarImages/', 'The published scans, by radar and moment'],
					['/api/productDetail', 'The steps and times of each product'],
					['/api/imageData', 'The pictures'],
					['the public page', 'Whether the overlays draw in a real browser']
				]
			},
			{ kind: 'p', text: 'The backend tier reads files:' },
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
			{ kind: 'p', text: 'Scan times come from the data or the file names (e.g., `..._20260826-0049.png`), so the age of a scan is measured.' }
		]
	},
	{
		id: 'cadence',
		q: 'How often does it check, and does that load your servers?',
		blocks: [
			{ kind: 'p', text: 'The checks run on schedules from 30 seconds (the internet connection) to 1 hour (certificates and slow products). Most radar and product checks run about once every two minutes, which sends radarca roughly 30 requests per minute.' },
			{ kind: 'p', text: 'The backend checks read mounted files and send radarca nothing. If our traffic is a problem, tell us, because the schedules are settings.' }
		]
	},
	{
		id: 'stages',
		q: 'What do the stages mean?',
		blocks: [
			{
				kind: 'table',
				head: ['Stage', 'Name', 'Question it answers'],
				rows: [
					['L0', 'Connectivity', 'Is the internet up, does DNS resolve, and does radarca answer?'],
					['L1', 'Product Freshness', 'Does radarca have recent data for each product?'],
					['LB1', 'Backend Products', 'Is each product being produced on time?'],
					['L2', 'Radar Scans', 'Does radarca have recent scans from each radar?'],
					['LB2', 'Backend Radar Arrival', 'Is each radar\'s data arriving on disk?'],
					['LB3', 'Backend Processing', 'Is each radar reaching the composite?'],
					['L3', 'Map Overlays', 'Do the overlays draw in a real browser?'],
					['L4', 'Image Quality', 'Do the pictures look plausible?'],
					['SRV', 'Servers', 'Is each server reporting, and does it have disk space? The names and readings need a login.']
				]
			},
			{ kind: 'p', text: 'The `L` stages depend on each other. If radarca can\'t be reached, the checks behind it are marked as skipped, so one fault doesn\'t turn the page red. The `LB` stages don\'t depend on radarca.' },
			{ kind: 'p', text: 'LB3 covers the gap between arrival and publication. A radar can arrive on disk and a product can be published on time while the product is computed from fewer radars than it should be. LB3 names the missing ones.' }
		]
	},
	{
		id: 'statuses',
		q: 'What is the difference between fail, error, warn, and skip?',
		blocks: [
			{
				kind: 'table',
				head: ['Status', 'Means', 'Example'],
				rows: [
					['pass', 'Checked and healthy', 'Scans arriving on time'],
					['warn', 'Degraded', 'A composite that is missing one radar'],
					['fail', 'The monitored thing is broken', 'No new scans from a radar'],
					['error', 'We could not determine its state', 'A request or a file read timed out'],
					['skip', 'Not evaluated', 'Something it depends on is down']
				]
			},
			{ kind: 'p', text: 'A `fail` is about the radar or the product, and an `error` is about our view of it. A screen full of `error` means that Sentinel can\'t see.' },
			{ kind: 'p', text: 'There are two kinds of `skip`. In a **cascade skip**, something the check depends on is broken, so Sentinel gives no opinion, and an open alarm stays open. In an **intrinsic skip**, the check ran and had nothing to assess, which counts as healthy. The drilldown says which one it was.' }
		]
	},
	{
		id: 'radar-down',
		q: 'How do you decide a radar is down?',
		blocks: [
			{ kind: 'p', text: 'The backend check looks for the radar\'s newest volume in the archive and compares its age with a limit for that radar. The radarca check compares the status radarca declares with the scans it publishes:' },
			{
				kind: 'table',
				head: ['Declared', 'Scans arriving?', 'Verdict'],
				rows: [
					['UP', 'yes', '`HEALTHY`'],
					['UP', 'no', '`GHOST_UP`, which the status alone would not show'],
					['DOWN', 'no', '`CONFIRMED_DOWN`, a known outage'],
					['DOWN', 'yes', '`STUCK_DOWN_FLAG`, an old status with good data'],
					['any', 'can\'t tell', '`OBSERVED_API_ERROR`']
				]
			}
		]
	},
	{
		id: 'thresholds',
		q: 'Why is one radar\'s threshold different from another\'s?',
		blocks: [
			{ kind: 'p', text: 'The check asks how old the newest scan is. That age includes the time between scans and the delay before a scan is published, and both differ between radars. The limits were fitted to measured ages, and an admin can change them.' },
			{ kind: 'note', text: 'A higher limit can\'t hide an outage. A radar without new scans passes any limit in time, so it is only reported later.' },
			{ kind: 'p', text: 'Where there isn\'t enough measurement to set a limit, the sub-check is left out. We don\'t show it as passed, because we didn\'t judge it.' }
		]
	},
	{
		id: 'systemic',
		q: 'Five radars went red at once. Is that five outages?',
		blocks: [
			{ kind: 'p', text: 'It is almost certainly one. Radars at Santa Cruz, Sonoma, East Bay, Coyote Valley, and Sawyer Ridge don\'t fail in the same second. The likely cause is a network link, a mount, or a server that they share.' },
			{ kind: 'p', text: 'Where a deployment watches several X-band radars, a fleet check recognizes this and raises one alarm for the group. The radars keep their separate verdicts. The C-band radar isn\'t counted, since it is a different band at a different site, and a failure of one radar still sends its own alert.' }
		]
	},
	{
		id: 'history',
		q: 'Can a past verdict change? Is the history trustworthy?',
		blocks: [
			{ kind: 'p', text: 'A past verdict can change. When a threshold is corrected, an admin can judge the old runs again with the new value, so that the record shows our best current understanding.' },
			{ kind: 'p', text: 'The history stays trustworthy because the measurements are never changed. The original verdict and the threshold behind it stay in the record, and a run without any data is never reclassified.' }
		]
	},
	{
		id: 'alerts',
		q: 'Who gets alerted, and how do I stop being paged for something I know about?',
		blocks: [
			{ kind: 'p', text: 'Recipients, escalation steps, and on-call schedules are under Admin → Alerts and Admin → Groups. By default, a `fail` or an `error` that isn\'t acknowledged becomes critical after 30 minutes, and a `warn` shows on the pages and doesn\'t page anyone.' },
			{ kind: 'p', text: 'Acknowledge an alarm to stop its messages. That stops them on all channels and for the whole team, because the person who acknowledges it takes it over. Removing the acknowledgment starts them again.' },
			{ kind: 'p', text: 'Use a silence for planned work. Silenced alarms still show on the dashboard and stay in the record. If an alarm looks wrong, please report it, since the cause may be a threshold that needs fixing.' }
		]
	},
	{
		id: 'image-pipeline',
		q: 'What happens to an image between its publication and a verdict appearing?',
		blocks: [
			{
				kind: 'table',
				head: ['Step', 'What happens'],
				rows: [
					['1. Resolve', 'Find the newest picture of the radar or the product.'],
					['2. Read', 'Read it from the archive, or from radarca without a mount.'],
					['3. Archive', 'Store it under its SHA-256 hash, so identical pictures are stored once.'],
					['4. Tier 1', 'Measure its coverage, intensity, structure, and perceptual hash.'],
					['5. Tier 2', 'Run the detectors on those pixels.'],
					['6. Compare', 'Compare its hash with the last run to catch a stuck feed.'],
					['7. Verdict', 'Take the worst result. A result that isn\'t on the OK list gives a `warn`.']
				]
			},
			{ kind: 'p', text: 'Tier 1 records what the picture is and has no thresholds. Tier 2 decides whether that is a problem. When a threshold turns out to be wrong, the judgment can be repeated on the stored measurements.' },
			{ kind: 'note', text: 'Image checks give a `warn` and never a `fail`. Sentinel can\'t tell an artifact from unusual weather, so a strange picture is a reason to look at it.' }
		]
	},
	{
		id: 'image-tests',
		q: 'What tests do you actually run on the image itself?',
		blocks: [
			{ kind: 'p', text: 'Tier 1 takes these measurements. A pixel counts as active when its alpha is above 10.' },
			{
				kind: 'table',
				head: ['Measurement', 'What it captures'],
				rows: [
					['Coverage', 'The share of the picture that has data'],
					['Intensity', 'The mean and spread of the brightest channel, and its three most common levels'],
					['Autocorrelation', 'Whether neighboring pixels agree, as weather does and noise doesn\'t'],
					['Perceptual hash', 'Whether two pictures look the same'],
					['SHA-256 and size', 'Whether two files are the same']
				]
			},
			{ kind: 'p', text: 'Tier 2 runs four detectors, and their thresholds can be changed:' },
			{
				kind: 'table',
				head: ['Detector', 'Trips when', 'Catches'],
				rows: [
					['Saturation', 'One color holds over 40% of the active pixels', 'A stuck color map or an encoder fault'],
					['Speckle', 'Over 35% of the active pixels have no active neighbor', 'Noise that looks like data'],
					['Range ring', 'A ring stands out by over 0.80 times the median across 50 range bins', 'Rings from calibration or clutter filtering (X-band only)'],
					['Frozen frame', 'The perceptual hash matches the last run', 'A feed that publishes the same picture again']
				]
			},
			{ kind: 'note', text: 'The saturation threshold is set per product. A forecast field such as water depth often has over 40% of its pixels in one color when nothing is wrong.' }
		]
	},
	{
		id: 'image-quiet-verdicts',
		q: 'Why do image checks so often say "quiet" or "low coverage" instead of pass or fail?',
		blocks: [
			{ kind: 'p', text: 'These results mean that a detector ran and the picture gave it too little to judge. They count as healthy:' },
			{
				kind: 'table',
				head: ['Verdict', 'Means'],
				rows: [
					['`OK_SAME_FRAME`', 'There is no new picture since the last check.'],
					['`QUIET_LOW_COV`', 'Coverage is below 5%. Pictures of a clear sky look alike, and the feed isn\'t stuck.'],
					['`QUIET_SLOW`', 'The product updates more slowly than we check it, so repeats are expected.'],
					['`OK_LOW_COV`', 'There are too few pixels to judge saturation.'],
					['`TOO_SPARSE` or `EMPTY`', 'There are too few active pixels for the detector to run.']
				]
			}
		]
	},
	{
		id: 'image-archive',
		q: 'Do you keep the images? Can I see what Sentinel actually saw?',
		blocks: [
			{ kind: 'p', text: 'Yes. The pictures that the image checks evaluate are stored. Clicking a cell in the timeline shows the picture behind that verdict, even after the original is gone.' },
			{ kind: 'p', text: 'A file is named by the SHA-256 hash of its own bytes. A damaged file no longer matches its name, identical pictures are stored once, and a verdict always points at the same bytes.' }
		]
	},
	{
		id: 'daily-report',
		q: 'What does the daily report tell me that the dashboard does not?',
		blocks: [
			{ kind: 'p', text: 'The dashboard shows what is true now. The daily report shows what happened over a day, and how much of it we could see.' },
			{ kind: 'p', text: 'The report has a row per radar and product with the availability, the time it was offline or degraded, the outages, and the short interruptions. The conclusive share at the bottom is the part of the day when Sentinel could form an opinion. If it is 93%, the other 7% is unknown.' },
			{ kind: 'p', text: 'Admin → Daily report sets whether a row comes from radarca, from the files, or from the worse of the two. A radar or product can also be left out, such as a radar that is offline for a season.' }
		]
	}
];

/** What Sentinel doesn't do, shown after the questions. */
export const FAQ_LIMITS: string[] = [
	'It doesn\'t judge the scientific quality of radar products. The image checks catch gross faults (e.g., a saturated, frozen, or empty picture), and they miss calibration errors and small biases.',
	'It doesn\'t see inside the processing. It can say that the composite was built without XSCR, and it can\'t say that the composite is wrong.',
	'It watches the three NEXRAD sites only where their data enters the AQPI composite.',
	'It can\'t tell whether a single radar stopped or the pipeline stopped publishing it. Comparing several radars separates the two.',
	'Its history is only as good as its thresholds, which are reviewed and corrected over time.'
];
