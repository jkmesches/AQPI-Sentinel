/**
 * Live refresh of the timeline grid, shared by the desktop and phone pages.
 *
 * Only the newest buckets can still change, so a refresh asks for those and
 * leaves the rest of the grid alone. At the 1-day step that is 2 days of runs
 * instead of 90.
 */
import type { TimelineBucket, TimelinePage } from '$lib/api';

/** The bucket still filling, and the one that was when the grid last loaded. */
const NEWEST = 2;

/**
 * Fetch the buckets that may have changed since the grid was last loaded.
 *
 * How far behind the grid is comes from the server's own bucket times, since a
 * browser's clock can be wrong by more than a bucket.
 *
 * @param newestHeld Start time of the newest bucket on screen.
 * @param pageLimit Buckets in a full page, the most a refresh may ask for.
 * @param fetchPage Fetches the newest `limit` buckets.
 * @returns A page that reaches back to `newestHeld`, or null when the grid is
 *   more than a page behind and must be loaded again.
 */
export async function fetchNewest(
	newestHeld: string,
	pageLimit: number,
	fetchPage: (limit: number) => Promise<TimelinePage>
): Promise<TimelinePage | null> {
	const page = await fetchPage(NEWEST);
	const newest = page.buckets[0];
	if (!newest) return null;
	const behind = (Date.parse(newest.ts) - Date.parse(newestHeld)) / (page.bucket_s * 1000);
	if (behind < page.buckets.length) return page;
	// One bucket more than the count, in case another starts before this request.
	const needed = behind + 2;
	if (needed > pageLimit) return null;
	const longer = await fetchPage(needed);
	// The computer can sleep between the two requests, and the count is then short.
	return longer.buckets.some((b) => Date.parse(b.ts) <= Date.parse(newestHeld)) ? longer : null;
}

/**
 * Put refreshed buckets into the grid.
 *
 * @param held Buckets on screen, newest first.
 * @param fresh Refreshed buckets, newest first, that reach back to `held[0]`.
 * @returns The grid with refreshed buckets replaced and new ones in front.
 */
export function mergeNewest(held: TimelineBucket[], fresh: TimelineBucket[]): TimelineBucket[] {
	const byTime = new Map(fresh.map((b) => [b.ts, b]));
	const newestHeld = held.length ? Date.parse(held[0].ts) : -Infinity;
	const added = fresh.filter((b) => Date.parse(b.ts) > newestHeld);
	return [...added, ...held.map((b) => byTime.get(b.ts) ?? b)];
}
