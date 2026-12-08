<script lang="ts">
	import { weekday, weekdayName, shortDate } from '$lib/dates';
	import { formatAmounts, kroner } from '$lib/format';
	import type { ShoppingItem, ShoppingOffer } from '$lib/types';
	import Icon from '$lib/ui/Icon.svelte';
	import Sheet from '$lib/ui/Sheet.svelte';

	interface Props {
		item: ShoppingItem;
		/** Afdelingens navn, for egne varer med en vare valgt. */
		department: string;
		/** Planens vare: I har den hjemme. */
		onhome: () => void;
		/** Vælg eller skift varen. */
		onpick: () => void;
		/** Egen vare: fjern den fra listen. */
		onremove: () => void;
		/** "Ikke dette tilbud": tilbuddet passer ikke til varen. */
		onreject: (offer: ShoppingOffer) => void;
		onclose: () => void;
	}
	let { item, department, onhome, onpick, onremove, onreject, onclose }: Props = $props();

	// Knapperne lader først arket glide ud. Så udføres handlingen, og rækken
	// får fokus igen, før vare-vælgeren eventuelt åbner.
	let after: (() => void) | null = null;
	function then(close: () => void, fn: () => void) {
		after = fn;
		close();
	}
</script>

<!-- Alt det, der ikke er at krydse af: hvor varen kommer fra, og hvad der kan gøres ved den. -->
<Sheet
	title={item.name}
	eyebrow={formatAmounts(item.amounts, item.unquantified) || undefined}
	onclose={() => {
		// Handlingen først: den kender stadig rækken, og den lukker selv arket.
		after?.();
		onclose();
	}}
>
	{#if item.kind === 'extra'}
		<p class="pad line">
			{#if item.ingredient_name}Vare: <b>{item.ingredient_name}</b> · {department}
			{:else}Ingen vare valgt. Den står under Andet.{/if}
		</p>
	{:else if item.staple}
		<p class="pad line">Fast vare: {item.staple}. Rettes under <a href="/rydop/faste">Ryd op</a>.</p>
	{:else if item.unknown}
		<p class="pad line">Appen kender ikke varen. Den står under Andet.</p>
	{/if}
	{#each item.offers ?? [] as offer (offer.id)}
		<div class="offer">
			<p class="eyebrow">Bilka-tilbud{offer.sure ? '' : ' · måske'}</p>
			<p class="what">{offer.heading}</p>
			<p class="small">
				{#if offer.price !== null}<b>{kroner(offer.price)}</b>{/if}{#if offer.pre_price}{' '}<s class="muted">{kroner(offer.pre_price)}</s>{/if}{#if offer.amount}{' · '}{offer.amount}{/if}
				{' · '}gælder til {weekdayName(offer.until).toLowerCase()} {shortDate(offer.until)}
			</p>
			{#if !offer.sure}<p class="small muted">Appen er ikke sikker på, at det er den samme vare.</p>{/if}
			<button type="button" class="btn sm" onclick={() => onreject(offer)}>Ikke dette tilbud</button>
		</div>
	{/each}
	{#if item.sources.length}
		<ul>
			{#each item.sources as src}
				<li class="pad small muted">{weekday(src.date)} · {src.meal}: {src.raw}</li>
			{/each}
		</ul>
	{/if}

	{#snippet footer(close)}
		<div class="btns">
			{#if item.kind === 'plan'}
				{#if item.unknown}<button type="button" class="btn" onclick={() => then(close, onpick)}>Vælg vare</button>{/if}
				<button type="button" class="btn" onclick={() => then(close, onhome)}><Icon name="home" />Har hjemme</button>
			{:else if item.kind === 'extra'}
				<button type="button" class="btn" onclick={() => then(close, onpick)}>{item.ingredient_name ? 'Skift vare' : 'Vælg vare'}</button>
				<button type="button" class="btn danger" onclick={() => then(close, onremove)}>Fjern fra listen</button>
			{/if}
		</div>
	{/snippet}
</Sheet>

<style>
	.offer {
		margin: 4px var(--gutter) 10px;
		padding: 12px 14px;
		border-radius: var(--r-tile);
		background: var(--soft);
		display: flex;
		flex-direction: column;
		align-items: flex-start;
		gap: 2px;
	}
	.offer p {
		margin: 0;
	}
	.offer .eyebrow {
		font-size: var(--fs-label);
		font-weight: 700;
		letter-spacing: 0.06em;
		text-transform: uppercase;
		color: var(--muted);
	}
	.offer .what {
		font-weight: 600;
	}
	.offer .btn {
		margin-top: 8px;
		background: var(--card);
	}
	.line {
		padding-block: 4px 8px;
	}
	.line b {
		font-weight: 600;
	}
	ul {
		list-style: none;
		margin: 0;
		padding: 0 0 4px;
	}
	li {
		padding-block: 3px;
	}
</style>
