<script lang="ts">
	import type { ItemCatalogo, Seccion } from '#lib/api/tipos.ts';
	import { api } from '#lib/api/index.ts';
	import { claveItem } from '#lib/formato.ts';
	import Tarjeta from './Tarjeta.svelte';
	let { c }: { c: Seccion } = $props();

	// «Ver más»: la portada ya trae las páginas 1-2 de cada sección (máx. 20);
	// se sigue paginando contra la API hasta agotar la sección.
	let items = $state<ItemCatalogo[]>(c.items);
	let pagina = $state(2);
	let hayMas = $state(!c.fija && c.items.length >= 20);
	let cargando = $state(false);

	let fila = $state<HTMLDivElement | null>(null);
	let puedeIzquierda = $state(false);
	let puedeDerecha = $state(false);

	function actualizarFlechas() {
		if (!fila) return;
		puedeIzquierda = fila.scrollLeft > 4;
		puedeDerecha = fila.scrollLeft < fila.scrollWidth - fila.clientWidth - 4;
	}

	function desplazar(dir: 1 | -1) {
		if (!fila) return;
		fila.scrollBy({ left: dir * fila.clientWidth * 0.8, behavior: 'smooth' });
	}

	$effect(() => {
		void items.length;
		actualizarFlechas();
		window.addEventListener('resize', actualizarFlechas);
		return () => window.removeEventListener('resize', actualizarFlechas);
	});

	async function verMas() {
		if (cargando || !hayMas) return;
		cargando = true;
		try {
			const p = await api.masDeSeccion(c.id, pagina + 1);
			pagina = p.pagina;
			const vistos = new Set(items.map(claveItem));
			const nuevos = p.items.filter((t) => !vistos.has(claveItem(t)));
			items = [...items, ...nuevos];
			hayMas = p.pagina < p.total_paginas && nuevos.length > 0;
		} catch {
			hayMas = false;
		} finally {
			cargando = false;
		}
	}
</script>

{#if items.length}
	<section>
		<h2 class="contenedor">{c.titulo}</h2>
		<div class="envoltura">
			<div class="fila" bind:this={fila} onscroll={actualizarFlechas}>
				{#each items as t (claveItem(t))}
					<div class="celda"><Tarjeta {t} /></div>
				{/each}
				{#if hayMas}
					<div class="celda mas">
						<button class="ver-mas" onclick={verMas} disabled={cargando}>{cargando ? 'Cargando…' : 'Ver más ›'}</button>
					</div>
				{/if}
			</div>
			{#if puedeIzquierda}
				<button class="flecha izq" onclick={() => desplazar(-1)} aria-label="Desplazar {c.titulo} a la izquierda">‹</button>
			{/if}
			{#if puedeDerecha}
				<button class="flecha dcha" onclick={() => desplazar(1)} aria-label="Desplazar {c.titulo} a la derecha">›</button>
			{/if}
		</div>
	</section>
{/if}

<style>
	section { margin: 22px 0; }
	h2 { font-size: 17px; font-weight: 700; margin-bottom: 10px; }
	.envoltura { position: relative; }
	.fila {
		display: grid; grid-auto-flow: column; grid-auto-columns: 26%; gap: 10px;
		overflow-x: auto; scroll-snap-type: x proximity; scroll-padding: 0 16px; padding: 0 16px 6px;
		overscroll-behavior-x: contain;
		scrollbar-width: none;
	}
	.fila::-webkit-scrollbar { display: none; }
	.celda { scroll-snap-align: start; }
	.mas { display: flex; align-items: stretch; }
	.ver-mas {
		flex: 1; min-height: 120px; border: 1px dashed var(--borde); border-radius: var(--radio);
		background: transparent; color: var(--acento); font-weight: 650; cursor: pointer;
	}
	.ver-mas:disabled { opacity: .55; cursor: default; }
	.flecha { display: none; }
	@media (min-width: 600px) { .fila { grid-auto-columns: 17%; } }
	@media (min-width: 900px) {
		.fila { grid-auto-columns: 124px; padding: 0 32px 6px; scroll-padding: 0 32px; gap: 12px; }
		.flecha {
			display: flex; align-items: center; justify-content: center;
			position: absolute; top: 50%; transform: translateY(-50%); z-index: 2;
			width: 38px; height: 38px; border-radius: 999px;
			border: 1px solid var(--borde); background: var(--superficie); color: var(--texto);
			font-size: 24px; line-height: 1; cursor: pointer;
			box-shadow: 0 4px 14px #0006; opacity: .92;
		}
		.flecha:hover, .flecha:focus-visible { opacity: 1; border-color: var(--acento); }
		.flecha.izq { left: 8px; }
		.flecha.dcha { right: 8px; }
	}
</style>
