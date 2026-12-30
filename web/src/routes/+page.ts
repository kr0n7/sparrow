import { api } from '#lib/api/index.ts';
import { PETICION_ACTIVA } from '#lib/formato.ts';

export const load = async () => {
	const [secciones, peticiones, estrenos] = await Promise.all([
		api.novedades(), api.peticiones(),
		api.estrenos().catch(() => null)
	]);
	return { secciones, estrenos: estrenos?.seccion ?? null, activas: peticiones.items.filter((p) => PETICION_ACTIVA.includes(p.estado)) };
};
