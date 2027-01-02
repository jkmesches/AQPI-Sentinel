<script lang="ts">
	import { auth } from '$lib/stores/auth.svelte';
	import NavLink from '$lib/components/NavLink.svelte';

	let { children }: { children: any } = $props();
</script>

{#if auth.loading}
	<div class="flex h-full items-center justify-center text-[12px] text-[var(--color-muted)]">
		checking authentication…
	</div>
{:else if !auth.isAdmin}
	<div class="flex h-full items-center justify-center">
		<div class="border border-[var(--color-fail)]/40 bg-[var(--color-fail)]/10 px-6 py-4 text-center">
			<div class="text-[12px] uppercase tracking-wider text-[var(--color-fail)] mb-1">admin only</div>
			<div class="text-[12px] text-[var(--color-default)]">
				{#if auth.user}
					Signed in as {auth.user.email} ({auth.user.role}), but this page requires admin role.
				{:else}
					<a class="underline" href="/login?next={encodeURIComponent('/admin/email')}">sign in</a>
					to access admin settings.
				{/if}
			</div>
		</div>
	</div>
{:else}
	<!-- Below 768 px the links are a wrapped row above the page, which a
	     176 px column beside it left no room for. -->
	<div class="flex h-full flex-col md:flex-row">
		<aside class="shrink-0 border-b border-[var(--color-border)] bg-[var(--color-canvas)] md:w-44 md:border-b-0 md:border-r">
			<div class="hidden px-3 py-3 text-[12px] uppercase tracking-[0.18em] text-[var(--color-faint)] md:block">
				admin
			</div>
			<nav class="flex flex-wrap text-[12px] md:flex-col" aria-label="Admin pages">
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/email"
				>
					Email / SMTP
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/digest"
				>
					Daily report
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/silences"
				>
					Silences
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/users"
				>
					Users
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/groups"
				>
					Groups
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/alerts"
				>
					Alert routing
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/thresholds"
				>
					Thresholds
				</a>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/admin/audit"
				>
					Audit log
				</a>
				<!-- Per-device push routing lives at /settings/devices because
				     it's user-scope (each user manages their own devices),
				     not admin-scope. Mirroring it here for discoverability —
				     most operators look in the admin sidebar first. -->
				<div class="mt-2 hidden border-t border-[var(--color-border)] pt-2 px-3 text-[12px] uppercase tracking-[0.18em] text-[var(--color-faint)] md:block">
					my account
				</div>
				<a
					class="px-3 py-2 hover:bg-[var(--color-elevated)] text-[var(--color-default)] hover:text-[var(--color-bright)]"
					href="/settings/devices"
				>
					My devices
				</a>
			</nav>
		</aside>
		<!-- Focusable, so the keyboard can scroll a page that has no controls. -->
		<!-- svelte-ignore a11y_no_noninteractive_tabindex -->
		<div class="min-h-0 min-w-0 flex-1 overflow-auto" tabindex="0" role="region" aria-label="Admin page">
			{@render children?.()}
		</div>
	</div>
{/if}
