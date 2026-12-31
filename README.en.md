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

Web application for managing movies and TV shows: catalog, requests, torrent indexer search, downloading and library import.

It runs in a Docker container and includes a web interface, REST API, worker and PostgreSQL database.

## Features

- Movie and TV catalog with TMDB data in Spanish.
- Requests for movies, seasons and episodes, with status tracking.
- Configurable torrent indexers, with query and download limits.
- Transmission and qBittorrent download clients.
- Library import using hard links.
- Spanish subtitles.
- Administrator and user roles, and API tokens.
- Optional Jellyfin synchronization and optional Plex notification.
- Migration from Sonarr, Radarr, Prowlarr and Seerr/Overseerr/Jellyseerr.

## Requirements

- Docker with Compose.
- 768 MB of RAM for the container.
- TMDB API read token.
- Transmission or qBittorrent reachable over the network.
- Downloads folder and library on the same filesystem, for hard links.

## Installation

```bash
git clone https://github.com/kr0n7/sparrow.git
cd sparrow
mkdir -p data
cp compose.example.yaml compose.yaml
cp sparrow.example.toml secretos.toml
chmod 600 secretos.toml
```

Edit `compose.yaml`:

- Access port, `8080` by default.
- Media path, `/srv/media` mounted at `/media` by default.
- `PUID` and `PGID` with access to downloads and the library.

Edit `secretos.toml` and set at least the TMDB token:

```toml
[tmdb]
token = "your-token"
```

Set the secrets file owner to the configured `PUID:PGID` and start:

```bash
sudo chown 1000:1000 secretos.toml
docker compose up -d --build
```

Open `http://<server>:8080` and create the administrator account.

## Initial setup

In the **Cuenta** section of the interface:

1. Add the download client, Transmission or qBittorrent.
2. Set the movie and TV library folders.
3. Add your indexers. Sparrow does not include predefined indexers.

Indexer and client credentials are stored in `secretos.toml`, one section per service. The `sparrow.example.toml` template shows the format.

## Basic use

1. Search for a movie or TV show in the catalog.
2. Select **Pedir** (request).
3. Sparrow searches the configured indexers and sends the download to the client.
4. When the download finishes, it imports the file into the library.
5. The request status updates until the title is available.

## Documentation

Documentation is in Spanish:

- [Installation](docs/INSTALACION.md): permissions, reverse proxy, updates and backups.
- [Configuration](docs/CONFIGURACION.md): environment variables, secrets and settings.
- [Indexers](docs/INDEXADORES.md): indexer types and templates.
- [Catalog](docs/CATALOGO.md): search and seasons.
- [Import](docs/IMPORTAR.md): migration from other applications.
- [API](docs/API.md): REST API and authentication.
- [How it works](docs/FUNCIONAMIENTO.md): architecture and workflow.

## Versioning

Semantic versioning: patch versions include fixes, minor versions add compatible features and major versions include incompatible configuration or data changes.

## License

GNU Affero General Public License v3.0 (AGPL-3.0). See [LICENSE](LICENSE).

Data from [TMDB](https://www.themoviedb.org/). This product uses the TMDB API but is not endorsed or certified by TMDB. Optional data from [TheTVDB](https://thetvdb.com/).
