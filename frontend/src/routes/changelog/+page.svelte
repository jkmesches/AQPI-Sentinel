<script lang="ts">
	import { releasesFor, type Release } from '$lib/releases';
	import { getSite } from '$lib/site';

	let siteName = $state('AQPI Sentinel');
	// Empty until the backend answers, so no note is shown and then removed.
	let releases = $state<Release[]>([]);
	$effect(() => {
		void getSite().then((s) => {
			siteName = s.name;
			releases = releasesFor(s.profile);
		});
	});
</script>

<svelte:head><title>Changelog · {siteName}</title></svelte:head>

<!-- The app shell hides overflow, so the page needs its own scroll region. It
     has no links to focus, so the region itself takes the keyboard (WCAG 2.1.1,
     which Svelte's rule does not know). -->
<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
<div class="h-full overflow-y-auto focus-visible:-outline-offset-2" tabindex="0" role="region" aria-label="Changelog">
<div class="mx-auto w-full max-w-[52rem] px-4 py-6">
	<h1 class="mb-5 border-b border-[var(--color-border)] pb-4 text-[18px] font-semibold tracking-[0.02em] text-[var(--color-bright)]">
		Changelog
	</h1>

	{#each releases as r (r.version)}
		<section class="mb-5">
			<h2 class="flex items-baseline gap-3 text-[13.5px] font-semibold text-[var(--color-bright)]">
				<span class="num">v{r.version}</span>
				<time class="num text-[12px] font-normal text-[var(--color-muted)]" datetime={r.date}>{r.date}</time>
			</h2>
			<ul class="mt-1.5 list-disc space-y-1 pl-5 text-[12.5px] leading-relaxed text-[var(--color-default)]">
				{#each r.notes as note (note)}
					<li>{note}</li>
				{/each}
			</ul>
		</section>
	{/each}
</div>
</div>
