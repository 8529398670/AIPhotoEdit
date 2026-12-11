# AIPhotoEdit

AIPhotoEdit is a small self-hosted web app where family and friends, with no
Photoshop or AI experience, can edit their own photos. People upload a photo,
describe the change they want, and an AI service (or the local PhotoCraft tool)
makes the edit. Every edit is kept as a version in a branching tree, so going
back is always safe. The first real job is adding family members who could not
attend into green-screen group photos.

It is a Python web server (Starlette + uvicorn) with no open signup: admins
hand out login links or a single invite link for a group chat. Data is stored
in one encrypted SQLite file.

The product brief is in [docs/PRODUCT.md](docs/PRODUCT.md).

## Features

- Photo upload with a per-photo page, a version tree and full-size download of
  any version. Photos are private to the uploader and admins until shared.
- Branching history: each edit records its prompt, provider, model and inputs.
  Edit from any version; other lines stay as branches.
- Prompt editing with one to four results shown side by side, "Keep this" and
  "More like this", and one-tap presets (a shared list kept by the owner or
  an instance admin, plus personal ones).
- Local crop, rotate, flip and resize in the browser, saved as new versions.
- Shared server API keys per provider (owner-managed, per instance) and
  personal keys, which take precedence; a monthly AI-edit allowance per user
  on the shared keys.
- Model lists refreshed automatically by a daily job, with owner overrides.
- Instances: one server hosts several isolated groups, each with its own
  accounts, photos, people, AI keys and log (`instances/<id>/` under the app
  directory). The owner creates them on the Instances screen.
- Link-based login (one-time, multi-use or expiring), invite links with PINs,
  optional password login, optional two-factor sign-in, API keys and an MCP
  endpoint.
- Encrypted records, encrypted file uploads, activity log, scheduled backups,
  webhooks and Prometheus metrics (each switchable in `config/config.yaml`).
- Add a person from any version of another photo: drag a box where they go,
  then Add. The AI is told to keep everyone already there (and, when faces
  are on, how many people the result should have).
- Zoom (wheel, pinch or buttons) and pan (drag; Space-drag while marking a
  box) on a photo, with Reset to see it whole.
- People: faces in uploads are found and grouped automatically. Name people,
  merge groups and fix mistakes; a person's best faces and description go
  with AI edits that add them.
- Batches (when the server runs on your own machine, not in Docker): point
  it at folders and image files on disk, and it finds and groups the people
  in them, reading the files where they are. People can be shared with the
  account's People or kept to the batch. Open a person to pick their photos
  (with a closeness slider) and copy them to a folder or download a zip.

Still planned per the brief: albums and share links.

## AI providers

Adapters live in `app/providers/`, one module per service:

| Provider | Module |
| --- | --- |
| Google Gemini | `gemini.py` |
| OpenAI (gpt-image) | `openai.py` |
| Meta | `meta.py` |
| Replicate | `replicate.py` |
| fal | `fal.py` |
| PhotoCraft (local, non-AI steps) | `photocraft.py` |

`base.py`, `http.py` and `run.py` hold the shared interface, HTTP helpers and
the single call that edits make. PhotoCraft expects `photocraft-cli` at
`/usr/local/bin/photocraft-cli` and is free to use. Keys are added in the app
(the AI services screen, and the owner's Shared AI keys screen), not in
`config.yaml`.

## Quick start

Requires Python 3 and bash. From the project root:

```bash
scripts/run.sh            # creates/updates .venv, runs the server in the foreground
scripts/login.sh          # prints a login link for the owner (user 1)
```

`scripts/run.sh` listens on the `server.host`/`server.port` from
`config/config.yaml` (127.0.0.1:20863 by default). Running it again from
another terminal replaces the running copy; `scripts/run.sh stop` stops it.

Login links work once by default. Useful variations:

```bash
scripts/login.sh 3 --uses 5                  # user 3, usable five times
scripts/login.sh --uses unlimited --expires 7d
scripts/login.sh --docker                    # link for the Docker deployment
```

Any other arguments to `scripts/run.sh` go to `python -m app`:

```bash
scripts/run.sh manage list-users
scripts/run.sh manage create-login --name "Grace" --role user
scripts/run.sh manage create-invite --user-id 1 --label "Family" --uses 10 --days 30
scripts/run.sh manage backup
scripts/run.sh manage paths                  # where state lives
scripts/run.sh config check                  # validate config.yaml
scripts/run.sh version
```

`manage` also covers `bootstrap-admin`, `reissue-login`, `set-disabled`,
`revoke-access`, `reset-2fa`, `delete-user`, `transfer-owner`, API key
commands, `restore`, `rotate-key` and `logs`. Run `python -m app manage` with no
command for the full usage text.

## Docker

There is deliberately no docker-compose; the scripts wrap a single hardened
`docker run`. Everything is driven by the `docker:` section of
`config/config.yaml`.

```bash
docker/run.sh             # build the image, replace the container, wait until healthy
docker/build.sh [tag]     # build only
docker/logs.sh            # follow the container log
docker/restart.sh         # restart without rebuilding
docker/update.sh          # git pull (fast-forward on master/main), then docker/run.sh
docker/restore.sh path/to/backup.tar.gz [old-secret.key]
docker/rotate-key.sh --yes
```

The image is `python:3.14-slim` (Debian) based. By default the port is published only
on 127.0.0.1 (`docker.bind_address`, `docker.host_port`), with the database
mounted from `docker.data_dir` (`./data`). Put a TLS reverse proxy (the config
is set up for Cloudflare Tunnel) in front for anything internet-facing, and
set `server.public_url` so generated links use the public address.
`docker/run.sh` asks before applying changed `docker:` settings, or takes
`--accept-docker-changes`.

### Faces

People uses the InsightFace `buffalo_l` models (face detection and
recognition), run through OpenCV. The weights are licensed for
non-commercial use only. Outside Docker, `misc/face_models.sh` downloads and
checks them into `~/.config/aiphotoedit/models`, where `scripts/run.sh` looks;
without them People stays off and the rest of the app works. The Docker image
fetches them at build time into `/app/face-models`, so it needs nothing extra
at run time.

## Configuration

- `config/config.yaml` is the one configuration file for the server and the
  Docker container. Nothing reads environment variables. Keys are tagged in
  the comments as live, restart or scripts-only; live keys are picked up
  within seconds and the owner's Settings screen edits the same file.
  `config/defaults.yaml` shows every default, and `config/config.example.yaml`
  is a template.
- `config/secret.key` is the encryption key (never committed, never baked into
  an image). Back it up together with the data; it is not included in
  scheduled backups.
- `config/language.yaml` holds all UI text. Editing it plus a restart rewords
  or translates the app; an empty value hides that element.
- State (database, storage, logs, backups) lives under `server.app_dir`; when
  empty that is `~/.config/aiphotoedit/`. In Docker it is `/app/data`, mounted
  from `docker.data_dir`. `scripts/run.sh manage paths` prints the real paths.
- `config/api.md`, `config/api.json`, `config/mcp.md` and `config/mcp.json` are
  the generated API and MCP references. Regenerate them with
  `scripts/api_docs.sh` after changing a route or tool.

## Project layout

```
app/            Python package (python -m app)
  core/         config, database, encryption, jobs, edit queue, logging, backups
  models/       data layer: photos, edits, AI keys and models, users, sessions
  routes/       HTTP routes, one module per area
  providers/    AI service adapters and PhotoCraft
  mcp/          Model Context Protocol endpoint
  apidocs/      API doc generation
  tests/        unit tests
config/         config.yaml, language.yaml, secret.key, generated API docs
docker/         Dockerfile and deploy scripts
scripts/        run.sh, login.sh, api_docs.sh, contract_check.sh, icons.sh
                (icons.sh redraws favicon.ico and the PNG app icons from static/icon.svg)
static/         frontend (HTML, JS, CSS, vendored libraries)
docs/           PRODUCT.md, the product brief
misc/           vendor.sh, downloads a browser library into static/vendor/;
                face_models.sh, downloads the face models
test-images/    sample green-screen group photos and people to insert
```

## Tests

Tests use the standard library `unittest`:

```bash
.venv/bin/python -m unittest discover app/tests
```

`scripts/api_docs.sh` notes that this suite also fails when the generated API
docs are out of date. `scripts/contract_check.sh <base_url> < key_file` runs
read-only checks of a running app against the ProjectPortal contract.

## Deploying and pushing

`gitPushUpdate.sh` stages everything, commits (numbering from the last commit
message, or using the message you pass), tags and pushes `master` to the
GitHub remote. To deploy on a server, use `docker/update.sh`.

## Origin

Scaffolded from the `python-webserver` skill (see `.skill-origin.yaml`), which
supplies the login, storage, Docker and config conventions. The photo, AI
provider and editing features are specific to this app.
