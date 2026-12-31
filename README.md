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

Aplicación web para gestionar películas y series: catálogo, peticiones, búsqueda en indexadores torrent, descarga e importación a la biblioteca.

Se ejecuta en un contenedor Docker e incluye interfaz web, API REST, worker y base de datos PostgreSQL.

## Funciones

- Catálogo de películas y series con datos de TMDB en español.
- Peticiones de películas, temporadas y episodios, con seguimiento de estado.
- Indexadores torrent configurables, con límites de consultas y descargas.
- Clientes de descarga Transmission y qBittorrent.
- Importación a la biblioteca con enlaces duros.
- Subtítulos en castellano.
- Usuarios con roles de administrador y usuario, y tokens de API.
- Sincronización opcional con Jellyfin y aviso opcional a Plex.
- Migración desde Sonarr, Radarr, Prowlarr y Seerr/Overseerr/Jellyseerr.

## Requisitos

- Docker con Compose.
- 768 MB de RAM para el contenedor.
- Token de lectura de la API de TMDB.
- Transmission o qBittorrent accesible por red.
- Carpeta de descargas y biblioteca en el mismo sistema de ficheros, para los enlaces duros.

## Instalación

```bash
git clone https://github.com/kr0n7/sparrow.git
cd sparrow
mkdir -p data
cp compose.example.yaml compose.yaml
cp sparrow.example.toml secretos.toml
chmod 600 secretos.toml
```

Edita `compose.yaml`:

- Puerto de acceso, por defecto `8080`.
- Ruta de medios, por defecto `/srv/media` montada en `/media`.
- `PUID` y `PGID` con permiso sobre descargas y biblioteca.

Edita `secretos.toml` y completa, como mínimo, el token de TMDB:

```toml
[tmdb]
token = "tu-token"
```

Ajusta el propietario del fichero de secretos al `PUID:PGID` configurado y arranca:

```bash
sudo chown 1000:1000 secretos.toml
docker compose up -d --build
```

Abre `http://<servidor>:8080` y crea la cuenta de administrador.

## Configuración inicial

En la sección **Cuenta** de la interfaz:

1. Añade el cliente de descarga, Transmission o qBittorrent.
2. Define las carpetas de películas y series de la biblioteca.
3. Añade tus indexadores. Sparrow no incluye indexadores predefinidos.

Las credenciales de indexadores y clientes se guardan en `secretos.toml`, en una sección por servicio. La plantilla `sparrow.example.toml` muestra el formato.

## Uso básico

1. Busca una película o serie en el catálogo.
2. Pulsa **Pedir**.
3. Sparrow busca en los indexadores configurados y envía la descarga al cliente.
4. Al terminar la descarga, importa el fichero a la biblioteca.
5. El estado de la petición se actualiza hasta quedar disponible.

## Documentación

- [Instalación](docs/INSTALACION.md): permisos, proxy inverso, actualización y copias de seguridad.
- [Configuración](docs/CONFIGURACION.md): variables de entorno, secretos y ajustes.
- [Indexadores](docs/INDEXADORES.md): tipos de indexador y plantillas.
- [Catálogo](docs/CATALOGO.md): búsqueda y temporadas.
- [Importar](docs/IMPORTAR.md): migración desde otras aplicaciones.
- [API](docs/API.md): API REST y autenticación.
- [Funcionamiento](docs/FUNCIONAMIENTO.md): arquitectura y flujo de trabajo.

## Versionado

Versionado semántico: la versión de parche incluye correcciones, la menor añade funciones compatibles y la mayor incluye cambios incompatibles de configuración o datos.

## Licencia

GNU Affero General Public License v3.0 (AGPL-3.0). Consulta [LICENSE](LICENSE).

Datos de [TMDB](https://www.themoviedb.org/). Este producto usa la API de TMDB, pero no está avalado ni certificado por TMDB. Datos opcionales de [TheTVDB](https://thetvdb.com/).
