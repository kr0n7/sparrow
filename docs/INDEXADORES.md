# Indexadores, límites y decisión

Un indexador es un tracker torrent donde Sparrow busca releases. Se gestionan en **Cuenta › Indexadores** o por API (`/api/v1/indexadores`). Las credenciales van en el fichero de secretos, en la sección que indiques en la ficha del indexador.

## Tipos

**Sparrow no trae ningún sitio predefinido.** Hay dos mecanismos genéricos y tú das de alta tus sitios desde **Cuenta › Indexadores › Añadir** (o por API), con tu URL y tus credenciales:

| Tipo | Para | Credenciales (sección de secretos) |
|---|---|---|
| Web con plantilla (`manual`) | Cualquier sitio HTML: la plantilla JSON dice cómo entrar, buscar y leer la tabla de resultados | `usuario` + `password`, o `cookie` |
| UNIT3D (`unit3d`) | Sitios con la API de UNIT3D | `token` (el de tu cuenta en ese sitio) |

En la GUI, al elegir tipo se rellena un ejemplo editable: en web, una plantilla inventada para adaptar rutas y selectores a tu sitio; en UNIT3D, los ajustes de categorías y seed mínimo. Al guardar, la plantilla se valida y los errores salen en el formulario. Después, **Probar** hace login y una búsqueda vacía para comprobar que los selectores leen filas. Todo indexador se puede editar y borrar desde la misma pantalla.

Ajustes útiles de un UNIT3D (`ajustes` en la ficha): `categorias` por tipo de obra, p. ej. `{"pelicula": ["1"], "serie": ["2"]}` (los ids de categoría de tu sitio), `seed_minimo_segundos` si el sitio exige un tiempo mínimo de seed, `freeleech` para pedir solo freeleech y `seed_ratio`.

### Ejemplo de plantilla web (sitio inventado)

```json
{
  "plantilla": {
    "nombre": "Mi tracker",
    "login": {"modo": "formulario", "ruta": "login",
              "campos": {"username": "{usuario}", "password": "{password}"},
              "prueba": {"ruta": "", "selector": "a[href*=\"logout\"]"}},
    "busqueda": {"ruta": "buscar", "parametros": [["q", "{texto}"]], "posicion_categorias": 1},
    "categorias": {"modo": "unir", "clave": "categoria", "separador": ";",
                   "por_tipo": {"pelicula": ["1"], "serie": ["2"]}},
    "filas": "table.resultados tr.fila",
    "titulo": {"selector": "a.titulo"},
    "descarga": {"selector": "a.descargar", "atributo": "href"},
    "detalles": {"selector": "a.titulo", "atributo": "href"},
    "tamano": {"selector": "td.tamano"},
    "seeders": {"selector": "td.seeders"},
    "leechers": {"selector": "td.leechers"},
    "fecha": {"selector": "td.fecha"},
    "formato_fecha": "hace"
  }
}
```

### Bloques de la plantilla

Va en `ajustes.plantilla` (JSON). Es un subconjunto de las definiciones Cardigann, en español:

| Bloque | Qué define |
|---|---|
| `login` | `modo`: `ninguno`, `cookie` (pegada en secretos), `post` (envía los campos) o `formulario` (lee el formulario y sus campos ocultos y lo envía); `ruta`, `campos` con `{usuario}` y `{password}`, `selector_error` y `prueba` (ruta y selector que indica sesión válida) |
| `busqueda` | `ruta`, `metodo`, `parametros` en orden (con `{texto}`), `parametros_freeleech` (sustituyen a los anteriores si activas `freeleech` en ajustes), posición de las categorías, filtros de texto y si añadir `S01E02` |
| `categorias` | Cómo van en la URL (`repetir` o `unir` con separador) e ids por tipo de obra (`pelicula`, `serie`) |
| `filas` | Selector CSS de cada resultado |
| `titulo`, `descarga`, `detalles`, `tamano`, `seeders`, `leechers`, `grabs`, `categoria`, `fecha` | Selector CSS, atributo, reemplazos, regex o parámetro de URL de cada campo |
| `factor_descarga`, `factor_subida` | Freeleech según qué selector exista en la fila |
| `ritmo` | `rss` (si participa en la ronda de RSS), `cache_minutos`, `max_paginas` |

Las cookies de sesión se guardan en `/data/sesiones/<id>.json` (0600, 30 días), no en la base. Si la sesión caduca se hace un único relogin; si una cookie pegada a mano caduca, se avisa y no se reintenta.

## Límite de peticiones (presupuestos)

Cada indexador tiene uno o varios presupuestos:

| Campo | Significado |
|---|---|
| `ventana_segundos` | Ventana deslizante (p. ej. 86400 = un día) |
| `max_consultas` | Búsquedas máximas en la ventana (vacío = sin límite) |
| `max_grabs` | Descargas de `.torrent` máximas en la ventana |
| `intervalo_min_segundos` | Pausa mínima entre dos peticiones al mismo indexador |

Garantías:

- Toda petición de red a un indexador (login, búsqueda, RSS, descarga, prueba) pasa por el gobernador, que **reserva el hueco antes de salir**. Una petición que se cuelga también cuenta.
- Sin presupuesto no hay petición: el trabajo se reprograma para el momento en que vuelve a haber hueco (`libre_desde`).
- El bloqueo es de PostgreSQL, así que vale aunque haya varios procesos.
- Además: **presupuesto global** opcional que suma todos los indexadores y **pausa global** (ajustes `indexadores.presupuesto_global` e `indexadores.pausa_global`).
- Cada llamada queda registrada (tipo, origen, resultado, código HTTP, latencia): `GET /api/v1/indexadores/{id}/llamadas`. El uso actual de cada ventana sale en la GUI y en `GET /api/v1/indexadores/{id}/presupuestos`.

Ahorro de consultas: los indexadores por API buscan por id de TMDB; los web, por título en español y, solo si no aparece la obra, por título original o alias (máx. 2 variantes). Una temporada se busca una vez para el pack y todos sus episodios. El RSS no consulta nada si no hay peticiones pendientes.

```bash
# Uso actual
curl -H "Authorization: Bearer $TOKEN" http://servidor:8080/api/v1/indexadores/1/presupuestos
# Cambiar el límite (admin): 300 consultas y 10 descargas al día, 2 s entre peticiones
curl -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '[{"ventana_segundos":86400,"max_consultas":300,"max_grabs":10,"intervalo_min_segundos":2}]' \
  http://servidor:8080/api/v1/indexadores/1/presupuestos
```

## Perfiles de huella

Cómo se presenta Sparrow ante cada indexador (`perfil_huella`). Sparrow se presenta como Sparrow; no imita a ningún otro programa.

| Perfil | Para | Qué envía | Presupuesto propuesto |
|---|---|---|---|
| `identificado` (por defecto) | Sitios que aceptan herramientas que se identifican | `User-Agent: Sparrow/<versión> (+bajo demanda)` (sustituible con las cabeceras del indexador), cabeceras mínimas | 300 consultas y 10 descargas al día, 2 s |
| `usuario` | Sitios que piden aspecto de navegador | `User-Agent` y `Accept-Language` que indiques (obligatorios), `Accept` de navegador, `Referer` de la propia web | 60 consultas y 5 descargas al día, 20 s + hasta 25 s aleatorios |

Para un sitio que pida ir despacio, baja su presupuesto y, si es web, pon `ritmo.rss: false` y `cache_minutos` en la plantilla: el ritmo lo decides tú por indexador. El perfil `usuario` no ejecuta JavaScript, no iguala la huella TLS de un navegador ni resuelve captchas. Respeta siempre las normas de cada sitio.

## Numeración oficial

Las peticiones y la biblioteca usan la numeración de TMDB; los trackers publican con la oficial. En series con mapa de temporadas ([CATALOGO.md](CATALOGO.md#temporadas-oficiales)):

- **Consulta**: los episodios pendientes se agrupan por temporada oficial y se busca esa.
- **Decisión**: el release se traduce a TMDB antes de evaluarlo; «S03E06» (oficial), «S01E54» (TMDB) y el absoluto «- 54» casan con el mismo episodio, y un pack de temporada oficial equivale a sus episodios TMDB.
- **Importación**: el fichero se casa en TMDB y se nombra en la numeración oficial (`Season 03/…S03E06`).

## Decisión

Rechaza:

- CAM, TS, TC, WORKPRINT y BR-DISK; releases sin seeders.
- Emparejamiento con la obra < 0,85; año a más de ±1 en películas; otra temporada o episodio.
- Calidad fuera del perfil; más de 100 MB/min en películas o 130 en series (o lo que diga el perfil).
- Sin audio en castellano si el perfil lo exige (idioma desconocido se admite: muchos trackers lo omiten).

Puntúa: resolución, fuente, castellano (+25), dual, proper/repack, seeders, freeleech y calidad del emparejamiento. Todos los candidatos se guardan con su puntuación o el motivo del rechazo, para poder revisar por qué se eligió uno.

## Probar un indexador

El botón **Probar** (`POST /api/v1/indexadores/{id}/probar`) hace login y una búsqueda vacía, dentro del presupuesto, y deja el resultado en los eventos.
