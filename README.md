[Español](README.md) | [English](README.en.md)

```
            _.._
         .-'_.._'-.
        /  __  __  \
       |  (o) (x)   |___
        \    __    /   _\
         '-.(  ).-'   /
        .--'    '--.
     .-'   __/||\__   '-.
    /     /   ||   \     \
   |     /____||____\     |
    \         ||         /
     '-.___  _||_  ___.-'
            (____)

   ____  ____   _    ____  ____   _____        __
  / ___||  _ \ / \  |  _ \|  _ \ / _ \ \      / /
  \___ \| |_) / _ \ | |_) | |_) | | | \ \ /\ / /
   ___) |  __/ ___ \|  _ <|  _ <| |_| |\ V  V /
  |____/|_| /_/   \_\_| \_\_| \_\\___/  \_/\_/
```

# Sparrow

Gestor de películas y series en un solo contenedor: peticiones, catálogo, búsqueda en indexadores torrent, envío al cliente de descargas, importación a la biblioteca y subtítulos. Sustituye a la combinación habitual de varias aplicaciones (gestor de peticiones, gestor de series, gestor de películas, gestor de indexadores y gestor de subtítulos) por **una aplicación, una base de datos y una interfaz**.

Interfaz en español, pensada primero para el móvil, con API REST y tokens para automatizarla.

## Características

- **Catálogo único TMDB en español** (es-ES, región ES) para películas y series, con alias en varios idiomas. Búsqueda tolerante: sin tildes, con o sin artículo, con año, «temporada 2», `S02`, `2x05` o título original.
- **Temporadas oficiales**: cuando la numeración de TMDB no coincide con la de los indexadores (habitual en anime), un mapa de temporadas por serie, obtenido de TVDB, de los grupos de episodios de TMDB o escrito a mano, traduce en las dos direcciones.
- **Peticiones** de películas, temporadas o episodios sueltos, con aprobación por administrador o automática, y seguimiento en vivo: buscando, descargando, disponible.
- **Indexadores sin sitios predefinidos**: Sparrow no trae ningún tracker de serie. Das de alta los tuyos desde la web, por API UNIT3D con tu token o como web con plantilla JSON (login por formulario, usuario y contraseña o cookie), con **límite de consultas y de descargas por indexador** (ventana, máximo, pausa mínima), límite global opcional, pausa global y **perfiles de huella**: Sparrow se presenta como Sparrow, o con cabeceras de navegador si el sitio lo pide.
- **Decisión automática**: descarta formatos de mala calidad, comprueba que el release es la obra correcta (título, año, temporada, episodio), aplica el perfil de calidad y de tamaño y prefiere audio en castellano.
- **Clientes de descarga configurables**: Transmission y qBittorrent, varios a la vez con prioridad, cada uno con sus carpetas y etiquetas por tipo de obra y su mapeo de rutas. Se dan de alta, prueban y editan desde la GUI.
- **Importación sin duplicar espacio**: enlaces duros de la carpeta de descargas a la biblioteca, para que el torrent siga sembrando. Carpetas de películas, series y anime configurables. Formatos de nombre compatibles con Plex, Jellyfin y Emby (`{tmdb-N}`).
- **Seed responsable**: el torrent se quita del cliente solo cuando cumple la regla de seed (ratio o tiempo, general o por indexador) y nunca se tocan torrents que no haya añadido Sparrow.
- **Subtítulos en castellano** cuando el fichero no trae audio ni subtítulos en español (OpenSubtitles, Subtitulamos, Gestdown, Podnapisi).
- **Aviso opcional a Plex** para refrescar la biblioteca.
- **Jellyfin manda en la identificación**: si configuras Jellyfin (ajuste `jellyfin` con su URL y el mapeo de rutas, clave API en secretos), el escaneo periódico sincroniza primero su mapa ruta de fichero → TMDB y solo adivina desde el nombre lo que Jellyfin aún no ha visto. Una sola identificación para todo el ecosistema, sin renombrar ficheros que siembran. El plugin Webhook de Jellyfin avisa a `POST /api/v1/webhooks/jellyfin` y la sincronización es por eventos, con el escaneo periódico como red de seguridad. Contrato único de biblioteca para el resto del ecosistema: `GET /api/v1/biblioteca/resumen`, `/biblioteca/obras?estado=en_biblioteca|sin_fichero`, `/biblioteca/obra/{tipo}/{tmdb_id}` y `POST /biblioteca/sincronizar`.
- **Migración desde el stack anterior**: importa obras, ficheros, vigilancia, descargas en curso, indexadores, clientes de descarga, usuarios y peticiones desde las bases de Sonarr, Radarr, Prowlarr y Seerr/Overseerr/Jellyseerr. Idempotente y con modo ensayo.
- **Usuarios y tokens**: login con usuario y contraseña, roles admin y usuario, tokens de API con ámbito (`lectura`, `peticiones`, `admin`).

## Beneficios frente a un stack de varias aplicaciones

| Stack de varias apps | Sparrow |
|---|---|
| Cada app con su base de datos; el estado de una petición y el de la biblioteca se desincronizan | Una sola base PostgreSQL que leen todos los módulos: lo que ves en la petición es lo que hay en la biblioteca |
| Series en TVDB y películas y peticiones en TMDB; la traducción de ids falla o cae en otra serie | Todo es TMDB. TVDB solo aporta la numeración oficial de temporadas |
| Búsqueda pensada para inglés | Búsqueda y parser de releases pensados para nombres en español |
| Cinco contenedores, cinco interfaces, cinco configuraciones y APIs entre ellas | Un contenedor, una interfaz, una API |
| Límites de indexador repartidos entre apps | Un gobernador único que garantiza el máximo de consultas y descargas por indexador, también ante fallos |
| Memoria: cinco runtimes | ~150 MiB en reposo para API, worker y PostgreSQL |

## Cómo funciona, en corto

```
petición ─▶ búsqueda en indexadores (dentro del límite) ─▶ decisión ─▶ cliente de descargas
        ─▶ seguimiento ─▶ importación por enlace duro a la biblioteca ─▶ subtítulos ─▶ disponible
        ─▶ el torrent sigue sembrando hasta cumplir la regla de seed
```

Detalle de la arquitectura y del flujo completo: [docs/FUNCIONAMIENTO.md](docs/FUNCIONAMIENTO.md).

## Instalación rápida (Docker)

Requisitos: Docker con Compose, unos 768 MB de RAM para el contenedor, un token de lectura de TMDB y un cliente Transmission o qBittorrent accesible por red. Descargas y biblioteca deben estar en el **mismo sistema de ficheros** para los enlaces duros.

```bash
git clone https://github.com/kr0n7/sparrow && cd sparrow
mkdir -p data
cp compose.example.yaml compose.yaml    # ajusta rutas, PUID/PGID y puerto
cp sparrow.example.toml secretos.toml   # rellena [tmdb] token y lo que uses
chmod 600 secretos.toml
sudo chown 1000:1000 secretos.toml      # propietario = PUID:PGID (1000 por defecto);
                                        # si no, ajusta PUID/PGID a tu uid/gid (id -u / id -g)
docker compose up -d --build
```

Abre `http://<servidor>:8080`, crea el primer administrador y, en **Cuenta**, da de alta el cliente de descargas, las carpetas de la biblioteca y tus indexadores (ninguno viene predefinido: [docs/INDEXADORES.md](docs/INDEXADORES.md) trae un ejemplo de plantilla).

Guía completa (requisitos, permisos, proxy inverso, copias de seguridad, actualización): [docs/INSTALACION.md](docs/INSTALACION.md).

## Documentación

| Documento | Contenido |
|---|---|
| [docs/INSTALACION.md](docs/INSTALACION.md) | Instalación con Docker Compose, permisos, primer arranque, actualización y copias de seguridad |
| [docs/CONFIGURACION.md](docs/CONFIGURACION.md) | Variables de entorno, fichero de secretos, ajustes, clientes de descarga y carpetas |
| [docs/FUNCIONAMIENTO.md](docs/FUNCIONAMIENTO.md) | Arquitectura y flujo petición → indexador → cliente → importación → subtítulos |
| [docs/INDEXADORES.md](docs/INDEXADORES.md) | Tipos de indexador, límites, perfiles de huella, plantillas y reglas de decisión |
| [docs/CATALOGO.md](docs/CATALOGO.md) | Catálogo TMDB, búsqueda en español, temporadas oficiales y parser de releases |
| [docs/IMPORTAR.md](docs/IMPORTAR.md) | Migración desde Sonarr, Radarr, Prowlarr y Seerr |
| [docs/API.md](docs/API.md) | API REST: autenticación, endpoints, modelo de datos, cola y gobernador |
| [docker/README.md](docker/README.md) | Servicios del contenedor e imagen |
| [backend/README.md](backend/README.md) | Desarrollo y tests del backend |
| [web/README.md](web/README.md) | Desarrollo de la GUI |

## Estructura del repositorio

```
.
├── Dockerfile               imagen única (GUI + Python + PostgreSQL 17 + s6-overlay)
├── compose.example.yaml     ejemplo de despliegue
├── sparrow.example.toml     plantilla del fichero de secretos (sin valores)
├── LICENSE                  AGPL-3.0
├── docker/                  servicios s6 y scripts de arranque
├── backend/                 API y worker (FastAPI, SQLAlchemy, Alembic)
│   ├── sparrow/             paquete Python (un subpaquete por módulo)
│   ├── migrations/          migraciones de la base de datos
│   └── tests/               pytest, sin red
├── web/                     GUI (SvelteKit, estática)
└── docs/                    documentación
```

## Licencia y créditos

Sparrow es software libre: [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0).

Usa datos de [TMDB](https://www.themoviedb.org/) (este producto usa la API de TMDB pero no está avalado ni certificado por TMDB) y, opcionalmente, de [TheTVDB](https://thetvdb.com/).

## Versionado

Semver honesto desde 1.0.0: parche para arreglos, menor para funciones, mayor solo si rompe configuración o datos. Sin inflar.
