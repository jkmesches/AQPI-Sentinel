/**
 * The name that shows beside a stream gauge or a camera while the pointer is over it.
 */
import type { GaugeProps } from './gaugePopup';

/** What the label needs from a MapLibre popup. */
interface Removable {
	remove(): unknown;
}

/**
 * Tell two gauges apart, since two of them can share a river reach.
 *
 * @param gauge The gauge.
 * @returns The USGS number, or the COMID where there is none.
 */
export function gaugeKey(gauge: GaugeProps): string {
	return gauge.siteNo || gauge.comid;
}

/**
 * Tell whether the reader has a pointer that can rest on a dot.
 *
 * A tap also sends mouse events, and the name would then cover the popup that
 * the tap opens.
 *
 * @param match The browser's media query function.
 * @returns False on a touch screen.
 */
export function canHover(match: (query: string) => { matches: boolean } = matchMedia): boolean {
	return match('(hover: hover)').matches;
}

/** Puts a name on the map beside a longitude and latitude. Gives nothing without a map. */
type OpenName = (name: string, at: [number, number]) => Removable | null | undefined;

/** Shows one marker's name at a time. */
export class NameLabel {
	readonly #open: OpenName;
	#shown: { key: string; popup: ReturnType<OpenName> } | null = null;

	/**
	 * @param open Puts a name on the map.
	 */
	constructor(open: OpenName) {
		this.#open = open;
	}

	/**
	 * Show a marker's name, in place of any other.
	 *
	 * Call it on each move of the pointer. Markers can touch, and the pointer then
	 * goes from one to the next without leaving the layer.
	 *
	 * @param key Tells the marker from the others.
	 * @param name Its name.
	 * @param at Its longitude and latitude.
	 */
	show(key: string, name: string, at: [number, number]): void {
		if (this.#shown?.key === key) return;
		this.clear();
		this.#shown = { key, popup: this.#open(name, at) };
	}

	/**
	 * Show a gauge's name, or its COMID if it has none.
	 *
	 * @param gauge The gauge under the pointer.
	 * @param at Its longitude and latitude.
	 */
	showGauge(gauge: GaugeProps, at: [number, number]): void {
		this.show(`gauge ${gaugeKey(gauge)}`, gauge.name || `COMID ${gauge.comid}`, at);
	}

	/** Take the name away. */
	clear(): void {
		this.#shown?.popup?.remove();
		this.#shown = null;
	}
}
