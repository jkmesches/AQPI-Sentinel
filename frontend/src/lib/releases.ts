/**
 * The release notes shown at /changelog, newest first.
 *
 * They are for the people who use the pages, so they leave out the operation of
 * the servers, which CHANGELOG.md covers. `validation_tests/test_release_notes.py`
 * checks that the version being built has an entry.
 *
 * The notes are prose, one per line, so the limit on a code line's length
 * doesn't apply to them.
 */

export interface Release {
	version: string;
	date: string;
	notes: string[];
}

/** A release as written here, with the notes on what only AQPI has kept apart. */
interface Entry {
	version: string;
	date: string;
	notes?: string[];
	aqpi?: string[];
}

const ENTRIES: readonly Entry[] = [
	{
		version: '0.25.0',
		date: '2027-01-02',
		notes: [
			'The pages show CSU\'s font, Poppins. Browsers used another font before.',
			'The search box stays when the left panel is closed.'
		],
		aqpi: [
			'The map has live cameras at rivers, beaches, and low roads around the Bay Area. Turn on "Cameras" and click one to see its newest picture.',
			'A camera\'s icon is bright when its picture is new and gray when it is old. A video camera marks the ones with live video.',
			'The search box finds cameras by place, road, or town.'
		]
	},
	{
		version: '0.24.0',
		date: '2027-01-01',
		notes: [
			'Playing the map is smooth. All layers change together, and the bar marks the frame that is on the map.',
			'The next frames load ahead of time, and a loop left playing picks up new frames.',
			'The nowcast shows its newest run. Near the present, the map could show an older one.',
			'Pinned probes show in an exported map image.',
			'The pages have less text, and the groups and devices pages fit a phone.'
		],
		aqpi: [
			'Stream gauges are colored by how full their rivers are for the day of the year, from brown for low to blue for high.',
			'A gauge\'s chart has a dashed line with the forecast of 18 hours ago, so you can see how close it came.',
			'A gauge\'s name appears when the pointer is over its dot.',
			'The search box finds lakes, ponds, reservoirs, and bays by name.',
			'The CoSMoS maps show their newest run.'
		]
	},
	{
		version: '0.23.0',
		date: '2027-01-01',
		notes: [
			'The "Element size" setting also changes the size of the pins, dots, and names on the map.',
			'The map\'s options show only their names, and the header no longer names the data source.',
			'The FAQ is shorter, and its link is in the footer. The version number in the footer opens this page.',
			'The pages for administrators fit a phone screen.',
			'The links in the daily report open the history of the check that each row is based on.'
		],
		aqpi: [
			'Selecting a product or a radar on the map no longer waits for radarca where the archive is available.',
			'Sentinel can check the radars and products from the archive, without the radarca website.'
		]
	},
	{
		version: '0.22.2',
		date: '2027-01-01',
		notes: ['Switching the theme no longer removes the overlays from the map.']
	},
	{
		version: '0.22.1',
		date: '2027-01-01',
		notes: [
			'The light theme\'s map has daytime colors, with blue water, green parks, and tan land.',
			'The light theme\'s pages are a soft sand color instead of white.',
			'The theme follows the light or dark setting of your system until you pick one.'
		]
	},
	{
		version: '0.22.0',
		date: '2027-01-01',
		notes: [
			'"Terrain" and "3D terrain" are one option.',
			'The Moment menu shows only when a radar is selected, and it lists only the moments that radar has.'
		],
		aqpi: [
			'The map has a Hydrology switch for rivers, dams, stream gauges, and watersheds.',
			'The map shows 1,032 dams from the National Inventory of Dams. A click opens the details of a dam.',
			'Search finds rivers, dams, stream gauges, and burn scars.',
			'About 210 stream gauges show observations, up from about 40.',
			'The CoSMoS products are drawn on the ground when the terrain is on.'
		]
	},
	{
		version: '0.21.0',
		date: '2027-01-01',
		aqpi: [
			'The stream gauge charts read the forecast and the observations from the archive.',
			'Stream gauges have names, and river gauges without observations show their forecast.'
		]
	},
	{
		version: '0.20.1',
		date: '2026-12-31',
		notes: ['The timeline\'s headings and color key fit a narrow screen.'],
		aqpi: ['The timeline shows the result of each CoSMoS cycle, so a skipped forecast run is visible.']
	},
	{
		version: '0.20.0',
		date: '2026-12-30',
		aqpi: ['Signed-in users have a Servers page with the load, memory, disk, and network readings of each server.']
	},
	{
		version: '0.19.2',
		date: '2026-12-30',
		aqpi: ['The images of a single elevation use the same reflectivity scale as the processed scan, from -35 to 80 dBZ.']
	},
	{
		version: '0.19.1',
		date: '2026-12-28',
		notes: ['The timeline remembers its sort order and its Live setting.'],
		aqpi: [
			'The radar rain products show current rain in millimeters.',
			'The legend of the radar rain products has numbers along its whole length.'
		]
	},
	{
		version: '0.19.0',
		date: '2026-12-27',
		notes: [
			'An open timeline no longer slows the other pages.',
			'The phone\'s uptime page shows its column labels in full and remembers its settings.'
		],
		aqpi: [
			'The daily report counts the composite files that are missing.',
			'The alarm for all of the X-band radars opens after 5 minutes without data.'
		]
	},
	{
		version: '0.18.0',
		date: '2026-12-23',
		aqpi: ['A new check, on trial, looks for radars that send files but show no rain while their neighbors do.']
	},
	{
		version: '0.17.1',
		date: '2026-12-22',
		aqpi: ['The C-band image is drawn at its true range. Its echoes were at 59% of their distance from the radar before.']
	},
	{
		version: '0.16.4',
		date: '2026-11-25',
		aqpi: ['The forecast layers on the map show the current model run. Some frames were weeks old before.']
	},
	{
		version: '0.16.0',
		date: '2026-11-24',
		notes: [
			'The pages have Colorado State University\'s colors and typeface.',
			'The smallest text is 12 px, and the pages fit phones and tablets.',
			'Screen readers and keyboards can reach the controls and tables.'
		]
	}
];

/**
 * Return the releases that changed something for this deployment's users.
 *
 * @param profile The radar network, as /api/version gives it.
 * @returns The releases, newest first, without the AQPI notes on XQPI.
 */
export function releasesFor(profile: string): Release[] {
	return ENTRIES.map(({ version, date, notes = [], aqpi = [] }) => ({
		version, date, notes: profile === 'xqpi' ? notes : [...aqpi, ...notes]
	})).filter((r) => r.notes.length > 0);
}
