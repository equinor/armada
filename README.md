# armada
Repository for integration tests of the Equinor Flotilla robotics system. The term armada points to the integration tests deploying a large number of containers beyond the ones provided by Flotilla to perform full integration tests.

## Purpose
The integration tests shall replicate normal operation and error situations that can occur for a robot mission in Flotilla and determine whether the system handles the situation as expected. Whenever changes are made to the system, the integration tests will execute to verify that the behavior remains consistent.

The following components are currently included in the integration tests:

- [Flotilla Frontend](https://github.com/equinor/flotilla/tree/main/frontend) (React), operated in a real browser
- [Flotilla Backend](https://github.com/equinor/flotilla/tree/main/backend) (C#)
- [Flotilla Broker](https://github.com/equinor/flotilla/tree/main/broker) (mosquitto mqtt broker)
- PostgreSQL database
- Azure Blob Storage (emulated with Azurite)
- [ISAR Robot](https://github.com/equinor/isar-robot) (your friendly neighbourhood mocked robot which provides the answers you need)
- [SARA](https://github.com/equinor/sara) (storage and analysis of robot acquired data)
- A local Keycloak realm (see [Authentication](#authentication))
- A gateway, the one entry point for browsers (see [The operator and the gateway](#the-operator-and-the-gateway))

## The operator and the gateway
What an operator does in a test, they do in the Flotilla frontend: scheduling a mission,
pausing, resuming and stopping it, maintenance mode, and sending the robots of a plant to
dock. A browser in a container of its own, driven by [Playwright](https://playwright.dev/python/),
is signed in as a user of the realm and clicks the same controls a person would.

The topology follows the deployed environments, as described by the Gateway API routes in
[robotics-infrastructure](https://github.com/equinor/robotics-infrastructure):

```
 "internet" network of one test         Docker network of one test
 ┌──────────────────────┐   443   ┌─────────────────────────────────────────────┐
 │ Microsoft Edge       │────────▶│ gateway (Envoy, TLS)                        │
 │  one context per user│         │  flotilla.armada.test/      → frontend:3001 │
 └──────────────────────┘         │  flotilla.armada.test/api/* → backend:8000  │
                                  │  sara.armada.test/          → sara:8100     │
                                  │  login.armada.test/         → keycloak:8080 │
                                  │                                             │
                                  │ backend, sara, isar ─https─▶ login.armada.test
                                  └─────────────────────────────────────────────┘
```

- **The gateway** is Envoy, which is what Istio's gateway is, with the deployed routes written
  out statically: the frontend at the root of the Flotilla hostname, the backend under `/api`
  with the prefix stripped, and SARA on a hostname of its own. It
  terminates TLS with a certificate from an authority generated for the test.
- **The frontend** is the deployed nginx image, given the `VITE_*` variables of the deployed
  frontend patch with the gateway's hostnames in them.
- **Users are outside the Docker network**, as they are outside the cluster. Microsoft Edge Stable runs in
  a container on a second network, which it shares with the gateway and nothing else. The
  three hostnames resolve to the gateway there, on port 443, and no service can be reached
  around it. The gateway's certificate is accepted by its public key, in place of a publicly
  trusted one. The tests drive the browser over Playwright's websocket, so nothing is
  installed on the test host; the image is built from
  `robotics_integration_tests/custom_images/browser` for the Playwright version in `uv.lock`.
  Playwright uses its Chromium driver with the `msedge` channel. The Edge container runs on
  `linux/amd64`, so Docker needs amd64 emulation on Apple Silicon.
  A browser context is one person: tests with several users give each a context of their own.
- **Keycloak is behind the gateway too**, where Entra ID is a public service. Browsers and
  services use the one issuer URL, `https://login.armada.test/realms/robotics`, and the
  services trust the test's authority through `SSL_CERT_FILE`.

Two things differ from the deployed environments on purpose. The test process itself still
talks to each service on its mapped port, for seeding data, minting tokens and asserting on
what the backend recorded; only the browser and the unauthorised probes are held to the
gateway. And ISAR is not routed through the gateway, as it is not when deployed.

Not everything is a click. The frontend has no page for creating a plant or a mission
definition, so those are seeded over the API. It does not offer a robot whose return home is
paused when scheduling a mission, so that one mission is scheduled over the API. And it only
pushes live updates to users who may operate a plant, so a user with read access reloads the
page to see a change.

### Page objects and selectors
`robotics_integration_tests/ui/flotilla.py` holds what a user can do. Every action is checked
against the request the frontend sent for it, because the frontend shows a refused request as
a banner at most. Elements are found by `data-testid`, never by text, which is translated; the
robot and mission status elements carry their status in `data-status`.

Browser tests call `create_dummy_mission` to create a definition via the API, then
`operator.schedule_mission(mission, robot)` to schedule it in the browser. The browser
doesn't return a run ID, so `wait_for_mission_run_of_mission` looks up the run via the API
using the definition ID.

### When a browser test fails
Run with a trace, which records every step with a snapshot of the page:

```bash
uv run pytest -s --tracing retain-on-failure robotics_integration_tests/test_operator_stops_mission.py
uv run playwright show-trace test-results/<test>/trace.zip
```

`show-trace` opens the trace in a browser on your machine, which
`uv run playwright install chromium` installs. Dropping the file on
[trace.playwright.dev](https://trace.playwright.dev) needs neither.

The browser's container has no display, so `--headed` is refused. `--screenshot only-on-failure`
and `--video retain-on-failure` record what it showed. CI uploads the traces of failed tests
as the `browser-traces` artifact.

## Authentication
The tests run with authentication **enabled and genuinely exercised**, but without Microsoft
Entra ID. A [Keycloak](https://www.keycloak.org/) container is the OpenID Connect issuer for the
whole stack: Flotilla and SARA run with `ASPNETCORE_ENVIRONMENT=IntegrationTest`, whose
`appsettings.IntegrationTest.json` sets `Authentication:Provider=Oidc`; ISAR is pointed at the
realm with `ISAR_OPENID_CONFIG_URL`; Flotilla acquires its downstream tokens from the realm too;
and the test process mints its own from the same issuer.

No app registrations, tenant or client secrets are needed. The fixtures assert that each service
rejects unauthenticated callers before any test runs, and the mission tests attempt unauthorised
interference mid-flight and then assert the mission completed unaffected. The interference is
attempted both ways: in the frontend, by a signed-in user without the role to operate the
plant, and straight at the API through the gateway, without a token, with a token for another
service, with too low a role, and with that user's own token taken out of the browser. ISAR is
probed on its own port, as by a caller already inside the cluster.

Robots register themselves, as they do in the deployed environments: once the installation
has been seeded, each ISAR instance announces itself over MQTT and Flotilla creates the robot
from that message. The fixtures wait for the robot to appear in `GET /robots` under the
container's ISAR ID, then assign its inspection area. ISAR announces its Docker-network alias
and internal API port, never its host-mapped port. Setup waits for telemetry to report `Home`
before yielding.

MQTT needs no secret either. A CA, a broker certificate and a password per broker user are
generated per test run in `robotics_integration_tests/utilities/mqtt_credentials.py`; the broker
assembles them into its configuration on startup. They live only in memory and in the containers
of that run. TLS and the broker's ACLs are exercised exactly as in a deployed environment.

### The realm
`robotics_integration_tests/custom_realms/robotics-realm.json` is imported at startup. It is also
what a developer mounts to run flotilla or sara against Keycloak locally, so a local run and a CI
run exercise the same clients, scopes and roles.

Unlike Entra, Keycloak does not derive the audience from the requested scope: each API has a
client scope — `isar-api`, `sara-api`, `flotilla-api`, `pointilla-api` — carrying a single
audience mapper onto `isar-test`, `sara-test` and so on. **Request exactly one API scope per
token**; two audience mappers make Keycloak emit `aud` as an array, which ISAR rejects.

Keycloak has no ad-hoc token endpoint, so a role set is chosen by picking the service account
that holds it:

| Client | Roles |
| --- | --- |
| `integration-tests` | every role the three services require |
| `integration-tests-limited-role` | `Role.ReadOnly.HUA` only — recognised, but insufficient |
| `integration-tests-no-role` | none |
| `flotilla-test` | used by Flotilla for its downstream ISAR/SARA calls |

The frontend signs users in through the public client `flotilla-frontend-test`, with the
authorization code flow and PKCE. The people are users of the realm, each with the username as
password:

| User | Roles |
| --- | --- |
| `operator-hua` | `Role.User.HUA` — operates the robots on Huldra |
| `operator-kaa` | `Role.User.KAA` — operates the robots on Kårstø, and sees nothing of Huldra |
| `readonly-hua` | `Role.ReadOnly.HUA` — sees Huldra, but may not operate its robots |
| `dev` | every role, for running the services locally |

Three things in the realm exist for MSAL, which the frontend signs in with:

- `flotilla-api` and `sara-api` are *default* scopes of the frontend's client. Entra lets a
  session ask for a token for a second API later; Keycloak only narrows a session's scopes on
  refresh, never widens them. A user's token therefore carries both audiences, as an array.
  That is the one exception to the rule above, and is harmless: the frontend calls Flotilla
  and SARA, which accept an array, and never ISAR, which does not.
- MSAL asks for `offline_access` on every login, which Keycloak only grants to a user holding
  the `offline_access` role. The users hold it for that reason alone.
- `profile` and `email` are declared in the realm file, because importing a realm that lists
  its own client scopes leaves out Keycloak's built-in ones.

Three protocol mappers exist only to satisfy `fastapi-azure-auth`'s Entra-shaped token model,
which ISAR uses: a hardcoded `ver`, a hardcoded `nbf` (Keycloak emits none, the library requires
it) and a flat `roles` claim, since the default nested `realm_access.roles` maps to neither
ISAR's `User.roles` nor .NET's `ClaimTypes.Role`.

## Run the integration tests through remote workflow call
To run the integration tests in a remote repository, this [workflow](./.github/workflows/run_integration_tests.yml) has been set up. 

In your repository, setup the following workflow:
```yaml
name: Run integration tests

# Chained off the deploy workflows rather than triggered directly by push or
# release. Both used to fire on the same event, so the tests started while the
# images were still building and pulled the previous :dev or :latest image.
#
# The names below must match the `name:` of deploy_to_development.yml and
# deploy_to_staging.yml. Renaming either one silently breaks this chain.
on:
  workflow_run:
    workflows: ["Deploy to Development", "Deploy to Staging"]
    types: [completed]
  workflow_dispatch:
    inputs:
      lane:
        description: "dev or latest"
        required: true
        default: latest

permissions:
  contents: read
  packages: read

concurrency:
  group: integration-tests-${{ github.event.workflow_run.name || inputs.lane }}
  cancel-in-progress: true

jobs:
  run-integration-tests:
    # A cancelled or failed deploy leaves the registry tag pointing at the
    # previous image, which is exactly what this workflow must not test.
    if: github.event_name != 'workflow_run' || github.event.workflow_run.conclusion == 'success'
    uses: equinor/armada/.github/workflows/run_integration_tests.yml@main
    with:
      # Pick lane from the deploy workflow that triggered us, or honor manual input
      lane: ${{ github.event_name == 'workflow_run'
            && (github.event.workflow_run.name == 'Deploy to Development' && 'dev' || 'latest')
            || inputs.lane }}
```

This snippet will enable you to run the integration tests manually, and automatically once the
deploy workflow that publishes the images has finished. It needs no repository secrets: the
suite mints its own MQTT credentials per run, authenticates against a local Keycloak realm, and
pulls the service images from public ghcr.io packages.

SARA's container fixture explicitly sets every built-in analysis workflow's
`OutputStorageAccount` to `AZURITE_ACCOUNT`, using the same local blob connection as raw
storage. Output blob containers inherit the input installation container (such as `hua`),
which the storage fixture creates in Azurite. SARA's startup validation remains enabled;
new built-in workflows must also be configured in
`robotics_integration_tests/custom_containers/sara.py`.

The input `lane` determines the image tag used for the internally developed packages like
Flotilla and ISAR. `lane=dev` pulls `ghcr.io/equinor/<image>:dev`, the newest development images
corresponding to the newest push to main; `lane=latest` pulls `ghcr.io/equinor/<image>:latest`,
the newest release. These packages are public, so no registry credential is needed.

Both lanes read a mutable tag, so the tests must not start until the deploy workflow that
writes that tag has finished. Triggering on `push`/`release` directly makes the two run in
parallel and the tests then pull the *previous* image. This is why the snippet above chains off
`workflow_run` instead. There is no propagation delay to wait out beyond that: both registries
are single-region Basic ACRs with no geo-replication, and the registry API only acknowledges the
manifest `PUT` once the tag resolves to the new digest, so a successful deploy run means the tag
is already pullable.

Note that this orders the lane's tag for the repository that triggered the run only. The three
image producing repositories share the `:dev` and `:latest` tags, so a concurrent deploy in
another repository can still swap a different service's image mid-run.

## Local development
Clone the repository and install dependencies with [uv](https://docs.astral.sh/uv/):
```bash
uv sync
```

The suite needs no secrets and no `.env`. Authentication runs against a local Keycloak realm and
the MQTT credentials are generated per run. The service images are public ghcr.io packages, so
no registry login is needed either.

With Docker running and `kubectl` and `helm` on `PATH`, run the full suite with:

```bash
uv run pytest -s .
```

The fixture regression tests need no Docker daemon or image pulls:

```bash
uv run --frozen pytest robotics_integration_tests/unit
```

To run the integration tests in parallel, leave the fixture regression tests out of the run:

```bash
uv run pytest -s -n auto --ignore=robotics_integration_tests/unit robotics_integration_tests
```

pytest-xdist queues two tests per worker, so with the fast fixture tests in the same session
half of the workers get no integration test until the first ones have finished.

Every test gets its own database containers, but the migrations run only once per run and
service. The migrated database is dumped to SQL, and each test's Postgres loads that dump when it
starts. Restoring, compiling and applying the migrations takes most of a minute per service,
which every test used to pay.

To run the dev lane, the same combination CI uses for a push to `main`:

```bash
export REGISTRY=ghcr.io/equinor
FLOTILLA_BACKEND_IMAGE=$REGISTRY/flotilla-backend:dev \
FLOTILLA_FRONTEND_IMAGE=$REGISTRY/flotilla-frontend:dev \
FLOTILLA_BROKER_IMAGE=$REGISTRY/flotilla-broker:dev \
ISAR_ROBOT_IMAGE=$REGISTRY/isar-robot:dev \
SARA_IMAGE=$REGISTRY/sara:dev \
GIT_REPOSITORY_FOR_MIGRATIONS_REF=dev \
SARA_GIT_REPOSITORY_FOR_MIGRATIONS_REF=dev \
uv run pytest -s -n auto --ignore=robotics_integration_tests/unit robotics_integration_tests
```

### SARA analysis tests

From the repository root, with Docker running and `kubectl` and `helm` on `PATH`:

```bash
uv run --frozen pytest robotics_integration_tests/test_simple_mission_is_successful.py
```

The successful three-tag mission always verifies completed SARA analysis.
Pytest starts a disposable kind cluster only when that mission runs. It
installs Argo from the pinned Helm chart in the
[fixture's Kustomize overlay](robotics_integration_tests/custom_containers/argo_install/kustomization.yaml).
Armada's existing Trivy workflow renders the same overlay and uploads
configuration findings to GitHub code scanning. This is not a container-image
or binary vulnerability scan. The fixture uses its own kubeconfig, not your current
Kubernetes context, and deletes the cluster after the test. To run without
Kubernetes, select tests with `-m "not sara_argo"` to exclude this mission.
The SARA image and migration ref must correspond, just as in the other
integration tests.

The real controller runs the Fencilla DAG SARA submits. Lightweight test workloads
read and write Azurite blobs instead of running the analyzer models. The mission
test checks the parsed result and downloads the artifacts SARA reports. The
pause/resume and parallel mission tests check that SARA associates inspections
with the right tasks and runs without needing completed analyses.

### Running against locally built images

By default the tests pull
`ghcr.io/equinor/{flotilla-backend,flotilla-frontend,flotilla-broker,sara,isar-robot}`. A change that
spans armada *and* one of those services therefore cannot be verified until the service change
is merged and an image published — even though the armada side is what proves the service side
works.

To close that gap, build the images from your local working copies:

```bash
scripts/build_local_images.sh           # build and verify
scripts/build_local_images.sh --run     # ... and run the full suite (requires kubectl and helm)
```

The script expects the sibling checkouts of the superrepo (`../isar`, `../isar-robot`,
`../flotilla`, `../sara`); override with `ISAR_DIR`, `ISAR_ROBOT_DIR`, `FLOTILLA_DIR`,
`SARA_DIR`. It verifies each image before handing back, because a subtly broken build otherwise
shows up only as an unexplained timeout several minutes into the suite.

The database schema is taken from the same local checkouts, via `FLOTILLA_MIGRATIONS_SOURCE_DIR`
and `SARA_MIGRATIONS_SOURCE_DIR`, so application code and schema always agree. The directory is
mounted read-only and copied into the migrations container, which means **uncommitted and
untracked migrations are picked up**. Set either variable on its own if you want to mix a local
schema with published images.

To run only the SARA analysis test against local images, use the environment
variables printed by the build script with `uv run --frozen pytest -m sara_argo robotics_integration_tests`.

Two things worth knowing:

- **`flotilla`, `sara` and `isar` are built from the working tree**, so uncommitted changes are
  included. **`isar-robot` is cloned**, so only committed changes are — the script warns if that
  checkout is dirty. It has to be cloned because its Dockerfile bind-mounts `.git`, and in the
  superrepo that is a submodule *file* rather than a directory.
- `isar-robot`'s `uv.lock` pins `isar` from PyPI, so the locally built `isar` wheel is installed
  over the released one.

The gateway and Keycloak are always the published images.

The frontend image must take its authority from `VITE_AUTH_AUTHORITY`, or it would sign in at
Entra ID whatever it is given. It only does so when `VITE_ENVIRONMENT` is `Local` or
`IntegrationTest`, which the fixture sets to the same value as `ASPNETCORE_ENVIRONMENT`. The fixture checks this and fails with that message rather than
letting every test time out at a Microsoft login page.
