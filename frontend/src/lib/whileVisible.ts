/** The part of a document that tells whether its tab is on screen. */
export interface Visibility {
	readonly hidden: boolean;
	addEventListener(type: 'visibilitychange', listener: () => void): void;
	removeEventListener(type: 'visibilitychange', listener: () => void): void;
}

/**
 * Call a function at an interval while the tab is on screen, and when it comes back.
 *
 * @param tick What to call.
 * @param everyMs The interval.
 * @param page The document.
 * @returns A function that stops the calls.
 */
export function whileVisible(
	tick: () => void, everyMs: number, page: Visibility = document
): () => void {
	const call = (): void => { if (!page.hidden) tick(); };
	const timer = setInterval(call, everyMs);
	page.addEventListener('visibilitychange', call);
	return () => {
		clearInterval(timer);
		page.removeEventListener('visibilitychange', call);
	};
}
