/**
 * The "Element size" setting, applied to what the map itself draws.
 *
 * The legend and the compass are HTML and take the size as a style. The pins,
 * the dots, and the names are layers of the map, so their sizes are layer
 * properties, some of them expressions, and each has to be multiplied in place.
 */

/** The part of a MapLibre map this module uses. */
export interface SizedMap {
	getLayersOrder(): string[];
	getLayer(id: string): { type: string } | undefined;
	getLayoutProperty(id: string, name: string): unknown;
	setLayoutProperty(id: string, name: string, value: unknown): unknown;
	getPaintProperty(id: string, name: string): unknown;
	setPaintProperty(id: string, name: string, value: unknown): unknown;
}

/** One size a layer type has. */
interface SizeProperty {
	name: string;
	group: 'layout' | 'paint';
	/** What MapLibre draws when the layer doesn't say. */
	fallback: number;
	/** The layout property without which the size has no effect. */
	needs?: string;
}

const SIZES: Readonly<Record<string, readonly SizeProperty[]>> = {
	circle: [
		{ name: 'circle-radius', group: 'paint', fallback: 5 },
		{ name: 'circle-stroke-width', group: 'paint', fallback: 0 }
	],
	symbol: [
		{ name: 'text-size', group: 'layout', fallback: 16, needs: 'text-field' },
		{ name: 'icon-size', group: 'layout', fallback: 1, needs: 'icon-image' }
	]
};

/** Where an expression's results start, and how far apart they are. */
const RESULTS: Readonly<Record<string, [number, number]>> = {
	interpolate: [4, 2],
	step: [2, 2]
};

/**
 * Multiply a size in a map style.
 *
 * A zoom may only be read at the top of an expression, so the results inside
 * an `interpolate` or a `step` are multiplied rather than the whole.
 *
 * @param value A number, an expression, or an older style's `{stops}`.
 * @param scale The factor.
 * @returns The same kind of value, larger or smaller.
 */
export function scaledSize(value: unknown, scale: number): unknown {
	if (typeof value === 'number') return value * scale;
	if (Array.isArray(value)) {
		const results = RESULTS[String(value[0])];
		if (!results) return ['*', scale, value];
		const [first, stride] = results;
		return value.map((part: unknown, i) =>
			(i >= first && (i - first) % stride === 0 ? scaledSize(part, scale) : part));
	}
	const stops = (value as { stops?: unknown } | null)?.stops;
	if (!Array.isArray(stops)) return value;
	return {
		...(value as object),
		stops: stops.map(([at, size]: [unknown, unknown]) => [at, scaledSize(size, scale)])
	};
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Keeps the map's pins, dots, and names at one size. */
export class MarkerSizes {
	/** By layer and property, the size the layer came with and the one it has now. */
	#known = new Map<string, { base: unknown; shown: unknown }>();

	/**
	 * Give all the markers and names on the map a size.
	 *
	 * Call it again after layers were added. One that already has the size is
	 * left alone, so a call from the map's own change event doesn't repeat.
	 *
	 * @param map The map, with its style loaded.
	 * @param scale The factor, 1 for the size the layers were written at.
	 */
	apply(map: SizedMap, scale: number): void {
		if (scale === 1 && this.#known.size === 0) return;
		for (const id of map.getLayersOrder()) {
			for (const size of SIZES[map.getLayer(id)?.type ?? ''] ?? []) {
				if (size.needs && map.getLayoutProperty(id, size.needs) === undefined) continue;
				this.#applyOne(map, id, size, scale);
			}
		}
	}

	/** Forget the layers, when a new style has replaced them. */
	forget(): void {
		this.#known.clear();
	}

	#applyOne(map: SizedMap, id: string, size: SizeProperty, scale: number): void {
		const now = size.group === 'paint'
			? map.getPaintProperty(id, size.name) : map.getLayoutProperty(id, size.name);
		const key = `${id} ${size.name}`;
		const known = this.#known.get(key);
		// A layer that was taken off and added again has its own size.
		const base = known && same(known.shown, now) ? known.base : now;
		const shown = scale === 1 ? base : scaledSize(base ?? size.fallback, scale);
		this.#known.set(key, { base, shown });
		if (same(shown, now)) return;
		if (size.group === 'paint') map.setPaintProperty(id, size.name, shown);
		else map.setLayoutProperty(id, size.name, shown);
	}
}
