/** Which products the map must mark as not updating. */

/** The part of a status row this needs. */
export interface ProductReading {
	target: string;
	status: string;
}

/**
 * Return the products whose freshness check fails or can't tell.
 *
 * radarca's check (L1) decides where it exists, and the check of the files (LB1)
 * decides for the others. A deployment that doesn't read radarca has only LB1.
 *
 * @param stages The status rows by stage, or undefined before they load.
 * @returns The status by product id, with healthy products left out.
 */
export function unhealthyProducts(
	stages: Readonly<Record<string, readonly ProductReading[]>> | undefined
): Record<string, string> {
	const out: Record<string, string> = {};
	const judged = new Set<string>();
	for (const stage of ['L1', 'LB1']) {
		const rows = (stages?.[stage] ?? []).filter((r) => !judged.has(r.target));
		for (const r of rows) {
			judged.add(r.target);
			if (r.status === 'fail' || r.status === 'error') out[r.target] = r.status;
		}
	}
	return out;
}
