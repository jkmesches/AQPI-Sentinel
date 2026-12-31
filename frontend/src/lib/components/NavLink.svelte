<script lang="ts">
	import { page } from '$app/state';
	let { href, label }: { href: string; label: string } = $props();
	const here = $derived(page.url.pathname === href);
	const active = $derived(here || (href !== '/' && page.url.pathname.startsWith(`${href}/`)));
</script>

<a
	{href}
	aria-current={here ? 'page' : active ? 'true' : undefined}
	class="px-2 py-1 text-[12px] uppercase tracking-wider {active
		? 'text-[var(--color-bright)] border-b border-[var(--color-bright)]'
		: 'text-[var(--color-muted)] hover:text-[var(--color-default)]'}"
>
	{label}
</a>
