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

A movie and TV show manager in a single container: requests, catalogue, torrent indexer search, hand-off to the download client, library import and subtitles. It replaces the usual combination of several applications (request manager, TV manager, movie manager, indexer manager and subtitle manager) with **one application, one database and one interface**.

The interface is in Spanish, designed mobile-first, with a REST API and tokens for automation.

> Note: this README is available in English and Spanish. The detailed documentation under [docs/](docs/) is currently in Spanish only.

## Features

- **Single TMDB catalogue in Spanish** (es-ES, ES region) for movies and shows, with aliases in several languages. Forgiving search: accents optional, with or without article, with year, "temporada 2", `S02`, `2x05` or original title.
- **Official seasons**: when TMDB numbering does not match the indexers' (common in anime), a per-show season map, taken from TVDB, from TMDB episode groups or written by hand, translates in both directions.
- **Requests** for movies, whole seasons or single episodes, with admin approval or automatic approval, and live tracking: searching, downloading, available.
- **Indexers with no predefined sites**: Sparrow ships with no tracker built in. You add your own from the web UI, through a UNIT3D API with your token or as a website with a JSON template (form login, username and password, or cookie), with **per-indexer query and grab limits** (window, maximum, minimum pause), an optional global limit, a global pause and **fingerprint profiles**: Sparrow presents itself as Sparrow, or with browser headers if the site requires them.
- **Automatic decision**: discards poor-quality formats, checks the release really is the requested title (title, year, season, episode), applies the quality and size profile and prefers Spanish audio.
- **Configurable download clients**: Transmission and qBittorrent, several at once with priority, each with its own folders and labels per media type and its own path mapping. They are added, tested and edited from the GUI.
- **Import without duplicating space**: hard links from the downloads folder into the library, so the torrent keeps seeding. Configurable movie, show and anime folders. Naming formats compatible with Plex, Jellyfin and Emby (`{tmdb-N}`).
- **Responsible seeding**: a torrent is removed from the client only once it meets the seed rule (ratio or time, global or per indexer), and torrents Sparrow did not add are never touched.
- **Spanish subtitles** when the file has neither Spanish audio nor Spanish subtitles (OpenSubtitles, Subtitulamos, Gestdown, Podnapisi).
- **Optional Plex notification** to refresh the library.
- **Migration from the previous stack**: imports titles, files, monitoring, in-progress downloads, indexers, download clients, users and requests from Sonarr, Radarr, Prowlarr and Seerr/Overseerr/Jellyseerr databases. Idempotent, with a dry-run mode.
- **Users and tokens**: username and password login, admin and user roles, scoped API tokens (`lectura`, `peticiones`, `admin`).

## Benefits over a multi-application stack

| Multi-app stack | Sparrow |
|---|---|
| Each app has its own database; request state and library state drift apart | A single PostgreSQL database read by every module: what you see in the request is what is in the library |
| Shows on TVDB, movies and requests on TMDB; id translation fails or lands on the wrong show | Everything is TMDB. TVDB only provides official season numbering |
| Search designed for English | Search and release parsing designed for Spanish release names |
| Five containers, five interfaces, five configurations and APIs between them | One container, one interface, one API |
| Indexer limits spread across apps | A single governor that guarantees the maximum queries and grabs per indexer, even across failures |
| Memory: five runtimes | ~150 MiB at rest for API, worker and PostgreSQL |

## How it works, in short

```
request ─▶ indexer search (within limits) ─▶ decision ─▶ download client
        ─▶ tracking ─▶ hard-link import into the library ─▶ subtitles ─▶ available
        ─▶ the torrent keeps seeding until the seed rule is met
```

Architecture and full flow details: [docs/FUNCIONAMIENTO.md](docs/FUNCIONAMIENTO.md) (Spanish).

## Quick install (Docker)

Requirements: Docker with Compose, about 768 MB of RAM for the container, a TMDB read token and a Transmission or qBittorrent client reachable over the network. Downloads and library must live on the **same filesystem** for hard links.

```bash
git clone https://github.com/kr0n7/sparrow && cd sparrow
mkdir -p data
cp compose.example.yaml compose.yaml    # adjust paths, PUID/PGID and port
cp sparrow.example.toml secretos.toml   # fill in [tmdb] token and whatever you use
chmod 600 secretos.toml
sudo chown 1000:1000 secretos.toml      # owner must be PUID:PGID (1000 by default);
                                        # otherwise set PUID/PGID to your uid/gid (id -u / id -g)
docker compose up -d --build
```

Open `http://<server>:8080`, create the first administrator and, under **Cuenta**, add the download client, the library folders and your indexers (none come predefined: [docs/INDEXADORES.md](docs/INDEXADORES.md) includes a template example, in Spanish).

The image is built from this repository; no public registry image is promised. Full guide (requirements, permissions, reverse proxy, backups, updates): [docs/INSTALACION.md](docs/INSTALACION.md) (Spanish).

## Documentation

The detailed documentation is in Spanish:

| Document | Contents |
|---|---|
| [docs/INSTALACION.md](docs/INSTALACION.md) | Docker Compose install, permissions, first start, updates and backups |
| [docs/CONFIGURACION.md](docs/CONFIGURACION.md) | Environment variables, secrets file, settings, download clients and folders |
| [docs/FUNCIONAMIENTO.md](docs/FUNCIONAMIENTO.md) | Architecture and the request → indexer → client → import → subtitles flow |
| [docs/INDEXADORES.md](docs/INDEXADORES.md) | Indexer types, limits, fingerprint profiles, templates and decision rules |
| [docs/CATALOGO.md](docs/CATALOGO.md) | TMDB catalogue, Spanish search, official seasons and release parser |
| [docs/IMPORTAR.md](docs/IMPORTAR.md) | Migration from Sonarr, Radarr, Prowlarr and Seerr |
| [docs/API.md](docs/API.md) | REST API: authentication, endpoints, data model, queue and governor |
| [docker/README.md](docker/README.md) | Container services and image |
| [backend/README.md](backend/README.md) | Backend development and tests |
| [web/README.md](web/README.md) | GUI development |

## Repository layout

```
.
├── Dockerfile               single image (GUI + Python + PostgreSQL 17 + s6-overlay)
├── compose.example.yaml     deployment example
├── sparrow.example.toml     secrets file template (no values)
├── LICENSE                  AGPL-3.0
├── docker/                  s6 services and start-up scripts
├── backend/                 API and worker (FastAPI, SQLAlchemy, Alembic)
│   ├── sparrow/             Python package (one subpackage per module)
│   ├── migrations/          database migrations
│   └── tests/               pytest, no network
├── web/                     GUI (SvelteKit, static)
└── docs/                    documentation (Spanish)
```

## Licence and credits

Sparrow is free software: [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0).

It uses data from [TMDB](https://www.themoviedb.org/) (this product uses the TMDB API but is not endorsed or certified by TMDB) and, optionally, from [TheTVDB](https://thetvdb.com/).

## Versioning

Honest semver from 1.0.0: patch for fixes, minor for features, major only when configuration or data breaks. No inflation.
