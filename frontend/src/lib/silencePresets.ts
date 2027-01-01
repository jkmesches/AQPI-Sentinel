/** The ready-made choices of alarms to silence. */

export type PresetKey = 'all' | 'all_radars' | 'all_products' | 'all_website' | 'custom';

export interface SilencePreset {
	key: PresetKey;
	label: string;
	matchers: Record<string, string>;
}

/**
 * Return the choices for this deployment.
 *
 * @param hasRadarca Whether it reads radarca. Without it the radar and product
 *   alarms come from the checks of the files, which have their own stages.
 * @returns The choices, in the order shown.
 */
export function presetsFor(hasRadarca: boolean): SilencePreset[] {
	return [
		{ key: 'all', label: 'All alarms', matchers: {} },
		{ key: 'all_radars', label: 'All radars', matchers: { stage: hasRadarca ? 'L2' : 'LB2' } },
		{ key: 'all_products', label: 'All products', matchers: { stage: hasRadarca ? 'L1' : 'LB1' } },
		{ key: 'all_website', label: 'All website', matchers: { stage: 'L0' } },
		{ key: 'custom', label: 'Custom matchers', matchers: {} }
	];
}

/**
 * Return the choice a saved matcher came from.
 *
 * @param value The matcher.
 * @param presets The deployment's choices.
 * @returns The choice, or "custom" for any other matcher.
 */
export function presetForValue(
	value: Readonly<Record<string, string>>, presets: readonly SilencePreset[]
): PresetKey {
	const keys = Object.keys(value);
	if (keys.length === 0) return 'all';
	if (keys.length > 1 || keys[0] !== 'stage') return 'custom';
	return presets.find((p) => p.matchers.stage === value.stage)?.key ?? 'custom';
}
