<!-- Shows the server pages to a signed-in user, and says why not to anyone else. -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { page } from '$app/state';
	import { auth } from '$lib/stores/auth.svelte';

	interface Props {
		/** The HTTP status of the last failed request, or null. */
		status: number | null;
		children: Snippet;
	}

	let { status, children }: Props = $props();
	const next = $derived(encodeURIComponent(page.url.pathname + page.url.search));
</script>

{#if auth.loading}
	<p class="p-6 text-[13px] text-[var(--color-muted)]">Loading…</p>
{:else if !auth.user || status === 401}
	<div class="p-6 text-[13px]">
		<h1 class="text-[15px] font-semibold text-[var(--color-bright)]">Servers</h1>
		<p class="mt-2 text-[var(--color-muted)]">
			Server names and readings are only shown to signed-in users.
		</p>
		<a
			class="mt-3 inline-block border border-[var(--color-border-strong)] px-3 py-1.5 text-[var(--color-bright)] hover:bg-[var(--color-elevated)]"
			href="/login?next={next}">Sign in</a
		>
	</div>
{:else if status === 404}
	<div class="p-6 text-[13px]">
		<h1 class="text-[15px] font-semibold text-[var(--color-bright)]">Servers</h1>
		<p class="mt-2 text-[var(--color-muted)]">No such server is set up on this Sentinel.</p>
		{#if page.params.number}
			<a
				class="mt-2 inline-block py-1 text-[var(--color-muted)] underline underline-offset-2 hover:text-[var(--color-bright)]"
				href="/servers">All servers</a
			>
		{/if}
	</div>
{:else}
	{@render children()}
{/if}
