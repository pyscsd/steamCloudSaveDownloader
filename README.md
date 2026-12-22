<p align="center">
<img src="https://github.com/pyscsd/steamCloudSaveDownloaderGUI/blob/master/steamCloudSaveDownloaderGUI/res/scsd_256.jpg?raw=true" width="128">
</p>

# steamCloudSaveDownloader
[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![Check and Build](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/check-test-build.yml/badge.svg)](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/check-test-build.yml/) [![Publish](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/publish.yml/badge.svg)](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/publish.yml/) [![Publish Web](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/publish-web.yml/badge.svg)](https://github.com/pyscsd/steamCloudSaveDownloader/actions/workflows/publish.yml/) [![PyPi](https://img.shields.io/pypi/v/scsd)](https://pypi.org/project/scsd/) [![GitHub Release](https://img.shields.io/github/v/release/pyscsd/steamCloudSaveDownloader)](https://github.com/pyscsd/steamCloudSaveDownloader/releases) [![Docker Hub](https://img.shields.io/docker/v/hhhhojeihsu/scsd?logo=docker&color=328fa8)](https://hub.docker.com/r/hhhhojeihsu/scsd)

Download and back up Steam Cloud saves

## :warning: DISCLAIMER
- This program is not affiliated with Valve or Steam. Steam is a trademark of Valve Corporation.
- Although this program has been thoroughly tested and is believed to comply with the Steam EULA, it comes without a warranty. Use it at your own risk. See [Rate Limit](#rate-limit) for details.

## Description
For supported games, Steam automatically uploads saves to the cloud so you can continue playing across devices. If a save becomes corrupted or you make an irreversible change in the game, Steam may overwrite the cloud copy with the latest save when you close the game.

You can view and download your saves from the [Steam Cloud storage page](https://store.steampowered.com/account/remotestorage). steamCloudSaveDownloader (`scsd`) checks those pages automatically and downloads saves when your local copies are out of date. It keeps backup copies locally so you can restore an earlier save if needed.

## Screenshots
<p float="left">
    <img src="./docs/images/scsd-web.png"/>
</p>

## :warning: Limitations
- `scsd` can only back up saves for games that support Steam Cloud. For other games, consider a local backup tool such as [GameSave Manager](https://www.gamesave-manager.com/).
- Steam uploads saves **after** you close the game. During a long gaming session, the latest backup available locally is the last save that Steam uploaded and `scsd` downloaded.
- If you play several short sessions, you may want to run `scsd` more frequently. Keep the [rate limit](#rate-limit) in mind when setting the frequency.

## Rate Limit
`scsd` applies Steam's daily API limit of 100,000 calls to its web requests. It stops sending requests to Steam once it reaches 85% of that limit, or 85,000 requests in a day.

The program waits a few seconds between requests, with a random delay each time. This reduces the chance that Steam will flag the traffic as a DDoS attack and potentially ban your account. The delays mean it may take a while to download all your cloud saves.

---

## Versions
- `scsd-cli` is the original command-line version of `scsd`.
- [`scsd-gui`](https://github.com/pyscsd/steamCloudSaveDownloaderGUI) is a standalone executable with a Qt interface.
- `scsd-web` provides an integrated web interface for managing `scsd` in a container.

## Installation
|OS               |Version|Installation Method|
|-----------------|-------|-------------------|
|Windows          |[scsd-gui](https://github.com/pyscsd/steamCloudSaveDownloaderGUI) (recommended)|[Download the latest executable](https://github.com/pyscsd/steamCloudSaveDownloaderGUI/releases)|
|                 |scsd-cli (this repo)|[Download the latest executable](https://github.com/pyscsd/steamCloudSaveDownloader/releases)|
|Linux            |scsd-cli (this repo)|PyPI with `pip install scsd`|
|                 |scsd-cli (this repo)|PyPI with `pip install scsd`|
|macOS            |scsd-cli (this repo)|PyPI with `pip install scsd`|
|[Docker](#docker)|scsd-web (recommended, this repo)|Docker Hub `hhhhojeihsu/scsd:web-latest`|
|                 |scsd-cli (this repo)|Docker Hub `hhhhojeihsu/scsd:latest`|

## `scsd-cli` Usage
Run `scsd -a <username>` to [log in to Steam](#authentication). Then run `scsd` to start downloading saves. Each game's saves are stored in the `data` directory under the game's [AppID](https://steamdb.info/apps/). If you enable rotation, `scsd` appends the `.scsd_<version_num>` suffix to older copies of each file.

To run `scsd` automatically at a set time, see [Scheduled Run](#scheduled-run).

For more usage details, see [Command Arguments](https://github.com/pyscsd/steamCloudSaveDownloader/wiki/Command-Arguments) and [Config File](https://github.com/pyscsd/steamCloudSaveDownloader/wiki/Config-File).

## Authentication
When you run `scsd -a <username>`, `scsd` saves a session file without storing your password in it. The session lasts about a month if your IP address stays the same. If you configure notifications, `scsd` will notify you when the session expires.

## Notifications
`scsd` can send notifications when downloads finish or an error occurs. For setup instructions, see [Config File](https://github.com/pyscsd/steamCloudSaveDownloader/wiki/Config-File).

- Discord
- Scripts

## Scheduled Run
`scsd` downloads saves to your device when it runs. To run it automatically, use an external scheduler.

- On Windows, use Task Scheduler.
- On Linux or macOS, use `cron`.

---

## Docker
The Docker images include a built-in scheduler that runs `scsd` at minute 39 of every other hour. You can find the images on [Docker Hub](https://hub.docker.com/r/hhhhojeihsu/scsd).

The examples below show how to run each version in Docker. Both examples bind-mount the `data` directory. The CLI example also shows how to authenticate.

### `scsd-cli`
```sh
mkdir data
docker run -d --name scsd -v ./data:/data -v /etc/localtime:/etc/localtime:ro hhhhojeihsu/scsd:latest
docker exec -it scsd scsd_auth <username>
```

### `scsd-web`
```sh
mkdir data
docker run -d --name scsd -v ./data:/data -v /etc/localtime:/etc/localtime:ro hhhhojeihsu/scsd:web-latest -p 8000:8000
# The web interface is available on port 8000.
```

### Volumes
- `/data` stores save files and other files used by `scsd`.
- `/config` stores the configuration file.
    - `scsd` looks for `scsd.conf` in this directory.
    - If `scsd.conf` is missing, `scsd` creates `scsd.conf.default`. If both files exist, `scsd.conf` takes precedence.

### Environment Variables
|Name        |Purpose|Default|
|------------|-------|-------|
|PUID        |Effective UID that `scsd` runs with|1000|
|PGID        |Effective GID that `scsd` runs with|1000|
|CRON_VAR    |Cron expression for scheduled runs|39 */2 * * *|
|AUTO_UPDATE |Set to `true` to enable automatic updates for `scsd`|false|
|SCSD_WEB_PUBLIC_URL |Public origin of scsd-web|Derived from the request|

---

## How to Build

### `scsd-cli`
```sh
pip install -r requirements-dev.txt

# Run
python ./scsd
```

### `scsd-web`
```sh
pip install -r requirements-web-dev.txt

# Typescript rebuild
npm ci --prefix web
npm run build --prefix web

# Run
python ./scsd -f scsd.conf --ipc &
python ./scsd-web -f scsd.conf --port 8000
```

---

## Special Thanks
- maer for beta testing.
