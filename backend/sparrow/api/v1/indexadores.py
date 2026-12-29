from fastapi import APIRouter, Depends, Response
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sparrow import secretos
from sparrow.auth.deps import Actor, requiere
from sparrow.db import get_sesion
from sparrow.errores import ErrorApi, no_encontrado
from sparrow.indexadores import gobernador
from sparrow.jobs import despertar_agotados, encolar
from sparrow.models import Indexador, Llamada, Presupuesto, Trabajo
from sparrow.schemas.comun import Pagina, Paginacion
from sparrow.schemas.indexadores import (
    IndexadorCrear, IndexadorEditar, IndexadorOut, LlamadaOut, PresupuestoIn, PresupuestoUso,
)
from sparrow.schemas.sistema import TrabajoOut

router = APIRouter(prefix="/indexadores", tags=["indexadores"])


def _out(i: Indexador) -> IndexadorOut:
    o = IndexadorOut.model_validate(i)
    o.secreto_presente = bool(i.secreto_ref) and secretos.existe(i.secreto_ref)
    return o


async def _cargar(s: AsyncSession, iid: int) -> Indexador:
    i = await s.get(Indexador, iid)
    if i is None:
        raise no_encontrado("indexador")
    return i


@router.get("", response_model=list[IndexadorOut])
async def listar(_: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    return [_out(i) for i in (await s.execute(select(Indexador).order_by(Indexador.prioridad, Indexador.id))).scalars()]


# Mecanismos genéricos que sabe construir la fábrica. Sparrow no predefine
# ningún sitio: el usuario da de alta el suyo con su URL y sus credenciales.
TIPOS = [
    {"tipo": "manual", "nombre": "Web con plantilla (HTML)", "url_base": "",
     "secreto_ref": None, "perfil_huella": "usuario",
     "claves": ["usuario", "password", "cookie"],
     "descripcion": "Cualquier sitio web: se define con una plantilla JSON en ajustes.plantilla."},
    {"tipo": "unit3d", "nombre": "UNIT3D (API con token)", "url_base": "",
     "secreto_ref": None, "perfil_huella": "identificado", "claves": ["token"],
     "descripcion": "Sitio UNIT3D con su API: URL base y token de tu cuenta."},
]


def _validar(tipo: str, ajustes: dict) -> None:
    """Tipo conocido y, en manuales, plantilla presente y válida."""
    from sparrow.indexadores.fabrica import TIPOS as FABRICA, validar_plantilla

    if tipo not in FABRICA:
        raise ErrorApi(422, f"tipo de indexador desconocido: {tipo} (válidos: {', '.join(sorted(FABRICA))})")
    if tipo == "manual":
        plantilla = (ajustes or {}).get("plantilla")
        if not plantilla:
            raise ErrorApi(422, "un indexador web necesita ajustes.plantilla (ver docs/INDEXADORES.md)")
        errores = validar_plantilla(plantilla)
        if errores:
            raise ErrorApi(422, "plantilla no válida: " + "; ".join(errores))


@router.get("/tipos")
async def tipos(_: Actor = Depends(requiere("lectura"))):
    from sparrow.indexadores.fabrica import TIPOS as FABRICA
    return [{**t, "secreto_presente": None,
             "presupuesto": gobernador.PRESUPUESTO_DEFECTO[t["perfil_huella"]][0]}
            for t in TIPOS if t["tipo"] in FABRICA]


@router.post("", response_model=IndexadorOut, status_code=201)
async def crear(datos: IndexadorCrear, _: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)):
    _validar(datos.tipo, datos.ajustes)
    d = datos.model_dump(exclude={"presupuestos"}, mode="json")
    i = Indexador(**d)
    presup = datos.presupuestos
    if presup is None:
        presup = [PresupuestoIn(**p) for p in gobernador.PRESUPUESTO_DEFECTO[datos.perfil_huella]]
    i.presupuestos = [Presupuesto(**p.model_dump()) for p in presup]
    s.add(i)
    try:
        await s.commit()
    except IntegrityError:
        raise ErrorApi(409, "ya existe un indexador con ese nombre") from None
    await s.refresh(i)
    return _out(i)


@router.get("/{iid}", response_model=IndexadorOut)
async def obtener(iid: int, _: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    return _out(await _cargar(s, iid))


@router.patch("/{iid}", response_model=IndexadorOut)
async def editar(iid: int, datos: IndexadorEditar, _: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)):
    i = await _cargar(s, iid)
    _validar(datos.tipo or i.tipo, datos.ajustes if datos.ajustes is not None else i.ajustes)
    for k, v in datos.model_dump(exclude_unset=True, mode="json").items():
        setattr(i, k, v)
    try:
        await s.commit()
    except IntegrityError:
        raise ErrorApi(409, "ya existe un indexador con ese nombre") from None
    await s.refresh(i)
    return _out(i)


@router.delete("/{iid}", status_code=204)
async def borrar(iid: int, _: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)):
    await s.delete(await _cargar(s, iid))
    await s.commit()
    return Response(status_code=204)


@router.get("/{iid}/presupuestos", response_model=list[PresupuestoUso])
async def presupuestos(iid: int, _: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    await _cargar(s, iid)
    return await gobernador.uso(s, iid)


@router.put("/{iid}/presupuestos", response_model=list[PresupuestoUso])
async def reemplazar_presupuestos(
    iid: int, datos: list[PresupuestoIn], _: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)
):
    await _cargar(s, iid)
    await s.execute(delete(Presupuesto).where(Presupuesto.indexador_id == iid))
    s.add_all(Presupuesto(indexador_id=iid, **p.model_dump()) for p in datos)
    await s.commit()
    s.expire_all()
    # Si el límite nuevo deja hueco, los trabajos dormidos por agotamiento no
    # deben esperar a la antigua hora de liberación. Si sigue agotado no se
    # despierta nada: la pasada quemaría consultas para chocar otra vez.
    # Multi-indexador: basta hueco en el editado; si otro sigue agotado, la
    # pasada graba de este y se reprograma por el otro.
    if await gobernador.con_hueco(s, iid):
        if await despertar_agotados(s):
            await s.commit()
    return await gobernador.uso(s, iid)


@router.get("/{iid}/llamadas", response_model=Pagina[LlamadaOut])
async def llamadas(iid: int, pag: Paginacion = Depends(), _: Actor = Depends(requiere("lectura")), s: AsyncSession = Depends(get_sesion)):
    await _cargar(s, iid)
    f = Llamada.indexador_id == iid
    total = (await s.execute(select(func.count()).select_from(Llamada).where(f))).scalar_one()
    items = (
        await s.execute(select(Llamada).where(f).order_by(Llamada.fecha.desc()).limit(pag.limite).offset(pag.desplazamiento))
    ).scalars().all()
    return Pagina(items=[LlamadaOut.model_validate(x) for x in items], total=total, limite=pag.limite, desplazamiento=pag.desplazamiento)


@router.post("/{iid}/probar", response_model=TrabajoOut, status_code=202)
async def probar(iid: int, _: Actor = Depends(requiere("admin")), s: AsyncSession = Depends(get_sesion)):
    await _cargar(s, iid)
    tid = await encolar(s, "indexadores.probar", {"indexador_id": iid}, clave_unica=f"probar:{iid}")
    return await s.get(Trabajo, tid)
