{{/* Expand the name of the chart. */}}
{{- define "novafabric.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Fully qualified app name. */}}
{{- define "novafabric.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{- define "novafabric.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{- define "novafabric.labels" -}}
helm.sh/chart: {{ include "novafabric.chart" . }}
{{ include "novafabric.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{- define "novafabric.selectorLabels" -}}
app.kubernetes.io/name: {{ include "novafabric.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
The one label that only the app pod carries. The bundled Postgres pod has the same
selector labels plus component=postgres, and a Service selector cannot require a label
to be absent. Not app.kubernetes.io/component: the NetworkPolicy and the disruption
budget select the app pod by that key being absent. Never add it to a matchLabels,
which is immutable on upgrade.
*/}}
{{- define "novafabric.appPodLabel" -}}
novafabric.ai/component: app
{{- end }}

{{- define "novafabric.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "novafabric.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Container image reference. `image.digest` (sha256:<64 hex>) pins the image by
content: the reference becomes repository:tag@digest, and the runtime pulls by
digest, so a re-pushed tag cannot change what runs.

A tag that already carries a digest ("0.109.0@sha256:...", the older way to pin)
still works on its own; combined with image.digest it would render two digests,
an invalid reference, so that pair is refused at render time.
*/}}
{{- define "novafabric.image" -}}
{{- $tag := .Values.image.tag | default .Chart.AppVersion | toString -}}
{{- if and .Values.image.digest (contains "@" $tag) -}}
{{- fail (printf "\n\nRefusing to render: image.tag %q already carries a digest and image.digest is also set.\n\nThe image reference would hold two digests, which no registry accepts. Keep one:\n\n  image:\n    tag: %q\n    digest: %q\n\nor leave image.digest empty and keep the digest in image.tag." $tag (splitList "@" $tag | first) .Values.image.digest) -}}
{{- end -}}
{{- if .Values.image.digest -}}
{{- printf "%s:%s@%s" .Values.image.repository $tag .Values.image.digest -}}
{{- else -}}
{{- printf "%s:%s" .Values.image.repository $tag -}}
{{- end -}}
{{- end -}}

{{/*
With image.requireDigest, no image the chart starts may be named by a tag alone:
a tag can be pushed again, a digest cannot.
*/}}
{{- define "novafabric.assertPinnedImages" -}}
{{- if .Values.image.requireDigest -}}
{{- if not (or .Values.image.digest (contains "@sha256:" (.Values.image.tag | toString))) -}}
{{- fail "\n\nRefusing to render: image.requireDigest is true and image.digest is empty.\n\nSet image.digest to the sha256 digest of the image you checked." -}}
{{- end -}}
{{- if and .Values.postgres.enabled (not (contains "@sha256:" .Values.postgres.image)) -}}
{{- fail "\n\nRefusing to render: image.requireDigest is true and postgres.image names no digest.\n\nWrite it as name:tag@sha256:<digest>, or set postgres.enabled=false." -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Postgres service name (bundled instance). */}}
{{- define "novafabric.postgresName" -}}
{{- printf "%s-postgres" (include "novafabric.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/* Resolved database host: bundled Postgres service or external host. */}}
{{- define "novafabric.dbHost" -}}
{{- if .Values.postgres.enabled }}
{{- include "novafabric.postgresName" . }}
{{- else }}
{{- required "externalDatabase.host is required when postgres.enabled is false" .Values.externalDatabase.host }}
{{- end }}
{{- end }}

{{/* Name of the secret holding the DB password. */}}
{{- define "novafabric.dbSecretName" -}}
{{- if and .Values.postgres.enabled .Values.postgres.auth.existingSecret }}
{{- .Values.postgres.auth.existingSecret }}
{{- else if and (not .Values.postgres.enabled) .Values.externalDatabase.existingSecret }}
{{- .Values.externalDatabase.existingSecret }}
{{- else }}
{{- printf "%s-db" (include "novafabric.fullname" .) | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}

{{- define "novafabric.dbSecretPasswordKey" -}}
{{- if and .Values.postgres.enabled .Values.postgres.auth.existingSecret -}}
{{- .Values.postgres.auth.existingSecretPasswordKey | default "password" -}}
{{- else if and (not .Values.postgres.enabled) .Values.externalDatabase.existingSecret -}}
{{- .Values.externalDatabase.existingSecretPasswordKey -}}
{{- else -}}
password
{{- end -}}
{{- end -}}

{{/* Shared environment for the nova container and its migration init container. */}}
{{- define "novafabric.env" -}}
{{- $user := .Values.externalDatabase.username -}}
{{- $db := .Values.externalDatabase.database -}}
{{- $port := .Values.externalDatabase.port | toString -}}
{{- if .Values.postgres.enabled -}}
{{- $user = .Values.postgres.auth.username -}}
{{- $db = .Values.postgres.auth.database -}}
{{- $port = "5432" -}}
{{- end -}}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ include "novafabric.dbSecretName" . }}
      key: {{ include "novafabric.dbSecretPasswordKey" . }}
- name: PGHOST
  value: {{ include "novafabric.dbHost" . | quote }}
- name: PGPORT
  value: {{ $port | quote }}
- name: PGUSER
  value: {{ $user | quote }}
- name: PGDATABASE
  value: {{ $db | quote }}
- name: NOVAFABRIC_METADATA_BACKEND
  value: "postgres"
- name: NOVAFABRIC_SERVER_BACKEND
  value: "postgres"
{{- /*
No password in the DSNs: libpq (psycopg, pg_dump) reads PGPASSWORD, and a
password holding @ / : # would change what the URL says.
*/}}
- name: NOVAFABRIC_METADATA_DSN
  value: "postgresql://$(PGUSER)@$(PGHOST):$(PGPORT)/$(PGDATABASE)"
- name: NOVAFABRIC_POSTGRES_DSN
  value: "postgresql://$(PGUSER)@$(PGHOST):$(PGPORT)/$(PGDATABASE)"
- name: NOVAFABRIC_HOME
  value: "/data/nova"
- name: NOVAFABRIC_EVIDENCE_DIR
  value: "/data/capsules/evidence"
{{- /*
State that otherwise defaults to the container's own filesystem ($HOME, the
working directory) and is lost with the pod. An extraEnv entry of the same name
replaces the path here, so no name is ever rendered twice.
*/}}
{{- $given := list }}
{{- range .Values.extraEnv }}{{- $given = append $given .name }}{{- end }}
{{- range $name, $path := dict "NOVAFABRIC_AUDIT_LOG_PATH" "/data/audit/audit.jsonl" "NOVAFABRIC_KEYRING_DIR" "/data/keyring" "NOVAFABRIC_VIEWS_DIR" "/data/nova/views" }}
{{- if not (has $name $given) }}
- name: {{ $name }}
  value: {{ $path | quote }}
{{- end }}
{{- end }}
{{- /*
Dashboard mode serves /data/capsules (--capsule-dir), outside NOVAFABRIC_HOME:
name it, or `nova backup create` in the pod leaves the capsules out. Server mode
keeps its store under the home.
*/}}
{{- if and (ne .Values.mode "server") (not (has "NOVAFABRIC_CAPSULE_DIR" $given)) }}
- name: NOVAFABRIC_CAPSULE_DIR
  value: "/data/capsules"
{{- end }}
{{- with .Values.extraEnv }}
{{- toYaml . | nindent 0 }}
{{- end }}
{{- end }}

{{/*
ADR-0230 D3 — refuse to render an unsafe combination silently.

`serve.insecure` disables the non-loopback bind refusal, so the dashboard is
served over plain HTTP guarded only by a shared token that holds `admin` scope
under ADR-0228 — full, irreversible power over signed evidence, including
DELETE /api/runs/{id} and POST /api/compliance/pii/erase.

This fails at RENDER time on purpose. NOTES.txt prints after a successful
install, which is after the exposure already exists, and nobody reads it twice.
A render-time failure is the only feedback that arrives before the risk does.

The acknowledgement is a fixed awkward string rather than a boolean: the unsafe
path stays possible but effortful, and `true` is far too easy to set by reflex.

M4 — `mode: dashboard` WITHOUT `serve.insecure` is refused here too. A pod must
bind beyond loopback for its Service and the kubelet probes to reach it, and
`nova serve` refuses any non-loopback bind without `--insecure` (exit 2,
`cli/serve.py:non_loopback_bind_refused`). That pair used to render cleanly and
then crash-loop; the bind policy is deliberate, so the chart — not the CLI —
gives way, and it does so before anything is deployed.
*/}}
{{- define "novafabric.assertSecurePosture" -}}
{{- $ack := default "" .Values.serve.acknowledgeInsecureExposure -}}
{{- $expected := "i-accept-serving-evidence-over-plain-http" -}}
{{- if and (eq .Values.mode "dashboard") (not .Values.serve.insecure) -}}
{{- fail (printf "\n\nRefusing to render: mode: dashboard with serve.insecure=false would crash-loop.\n\nA pod must bind beyond loopback (--host 0.0.0.0) for its Service and the kubelet's\nprobes to reach it, and `nova serve` refuses any non-loopback bind without --insecure\n(exit 2). That refusal is deliberate (ADR-0230): the dashboard's shared token holds\n`admin` scope (ADR-0228) -- full, irreversible power over signed evidence.\n\nTwo ways to proceed:\n\n  1. RECOMMENDED -- use mode: server (the default; `nova server start`), the multi-user\n     REST API with OIDC/RBAC, which needs no such flag.\n\n  2. Run the dashboard anyway: terminate TLS at the ingress in front of it, and accept\n     the plain-HTTP hop inside the cluster explicitly in your own values file:\n\n       mode: dashboard\n       serve:\n         insecure: true\n         acknowledgeInsecureExposure: %s\n\nSee ADR-0230 and deploy/helm/novafabric/README.md." $expected) -}}
{{- end -}}
{{- if .Values.serve.insecure -}}
{{- if ne $ack $expected -}}
{{- fail (printf "\n\nRefusing to render: serve.insecure=true exposes the NovaFabric dashboard over plain HTTP,\nguarded only by a shared token that carries `admin` scope (ADR-0228) and therefore full,\nirreversible power over signed evidence -- DELETE /api/runs/{id}, POST /api/compliance/pii/erase,\nPOST /api/seal/{id}/bypass, POST /api/admin/roles.\n\nThis combination matches none of ADR-0042's four named, tested and supported deployment tiers.\n\nTwo ways to proceed:\n\n  1. RECOMMENDED -- use the default mode: server (`nova server start`), which has\n     OIDC/RBAC. (serve.insecure=false is not an option for mode: dashboard: inside\n     a pod the dashboard cannot start without it.)\n\n  2. Accept the exposure explicitly -- and terminate TLS at the ingress in front of\n     it -- recording the choice in your own values file:\n\n       serve:\n         insecure: true\n         acknowledgeInsecureExposure: %s\n\nSee ADR-0230 and deploy/helm/novafabric/README.md." $expected) -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
ADR-0230 D5 — the default flip must not be silent on upgrade.

Before v0.102.0 the chart shipped `mode: dashboard` + `serve.insecure: true`. An
operator upgrading with a values file that never mentioned either now silently
gets a different component on a different port. Changing what a deployment runs
without saying so is not acceptable even when the new behaviour is safer, so a
values file that pins neither key is asked to state its intent once.

`upgradeAcknowledged` exists only to be set once during that upgrade; a fresh
install is unaffected because a fresh install has no previous behaviour to lose.

An upgrade of a release that already runs chart 0.102.0 or newer is let through:
the running Deployment's `helm.sh/chart` label says so. Where it cannot be read
(`helm template`, a client-side dry run) or names an older version (a checkout
before 0.110.0 packaged as 0.1.0), the upgrade is refused.
*/}}
{{- define "novafabric.assertUpgradeAcknowledged" -}}
{{- if and .Release.IsUpgrade (not .Values.upgradeAcknowledged) -}}
{{- if not (hasKey .Values "modePinnedByOperator") -}}
{{- $running := lookup "apps/v1" "Deployment" .Release.Namespace (include "novafabric.fullname" .) -}}
{{- $label := dig "metadata" "labels" "helm.sh/chart" "" $running -}}
{{- $version := $label | trimPrefix (printf "%s-" .Chart.Name) | regexFind "^[0-9]+\\.[0-9]+\\.[0-9]+" | default "0.0.0" -}}
{{- if semverCompare "<0.102.0" $version -}}
{{- fail "\n\nRefusing to upgrade: the chart defaults changed in v0.102.0 (ADR-0230).\n\n  mode:            dashboard  ->  server      (nova server start, with OIDC/RBAC)\n  serve.insecure:  true       ->  false       (no non-loopback plain-HTTP bind)\n\nThe old pair matched none of ADR-0042's supported deployment tiers: it served a\ndashboard capable of irreversible evidence operations over plain HTTP, behind one\nshared token. It was also documented as \"read-only\", which it has not been since v0.8.\n\nIf you relied on the old defaults, restore them explicitly:\n\n  mode: dashboard\n  serve:\n    insecure: true\n    acknowledgeInsecureExposure: i-accept-serving-evidence-over-plain-http\n  upgradeAcknowledged: true\n\nIf you want the new, safer defaults, confirm you have read this:\n\n  upgradeAcknowledged: true\n\nAlready on chart 0.102.0 or newer? Then the chart could not read the running\nDeployment here; set upgradeAcknowledged: true.\n\nSee CHANGELOG.md and ADR-0230." -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Issue #223 — production installs take the database password from an existing
Secret only.

`externalDatabase.requireExistingSecret` is opt-in (values-production.yaml sets
it). When set, every path that would put a password into chart values — and so
into the chart-managed `<release>-db` Secret and Helm's own release record — is
refused at render time:

  * postgres.enabled=true: the bundled evaluation Postgres takes its password
    from postgres.auth.password (no stock value; required for the bundled
    Postgres, see novafabric.assertDbPassword);
  * externalDatabase.existingSecret empty: the chart would build the Secret
    from externalDatabase.password;
  * externalDatabase.password non-empty: unused once existingSecret is set, but
    still stored in the release record that `helm get values` prints.
*/}}
{{- define "novafabric.assertExistingSecret" -}}
{{- if .Values.externalDatabase.requireExistingSecret -}}
{{- if .Values.postgres.enabled -}}
{{- fail "\n\nRefusing to render: externalDatabase.requireExistingSecret=true but postgres.enabled=true.\n\nThe bundled Postgres is for evaluation only; its password comes from\npostgres.auth.password in values. Set postgres.enabled=false and point\nexternalDatabase at a managed Postgres whose password lives in a Secret you\ncreate (externalDatabase.existingSecret). See deploy/helm/novafabric/README.md." -}}
{{- end -}}
{{- if not .Values.externalDatabase.existingSecret -}}
{{- fail "\n\nRefusing to render: externalDatabase.requireExistingSecret=true but externalDatabase.existingSecret is empty.\n\nCreate the Secret yourself, e.g.\n\n  kubectl create secret generic nova-db --from-literal=password=...\n\nand set externalDatabase.existingSecret=nova-db (and existingSecretPasswordKey\nif the key is not `password`)." -}}
{{- end -}}
{{- if .Values.externalDatabase.password -}}
{{- fail "\n\nRefusing to render: externalDatabase.requireExistingSecret=true but externalDatabase.password is set.\n\nThe password is read from externalDatabase.existingSecret; a value here is unused\nbut is still stored in the Helm release record (`helm get values`). Remove it." -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
The bundled Postgres has no default password. A literal default (it used to be
"nova") ships the same credential to every install that never overrides it.

The chart does not generate one with `lookup` either: `lookup` returns nothing
under `helm template`, `--dry-run` and most GitOps controllers, so the password
would change on every render, and on an existing volume a new password locks
the server out (Postgres applies POSTGRES_PASSWORD only when it first creates
its data directory). So rendering fails until the operator chooses one.

Included by every template that would otherwise render with an empty password
(deployment, secret-db, postgres): Helm renders templates independently, and
the first failure wins.
*/}}
{{- define "novafabric.assertDbPassword" -}}
{{- if .Values.postgres.enabled -}}
{{- if and .Values.postgres.auth.password .Values.postgres.auth.existingSecret -}}
{{- fail "\n\nRefusing to render: both postgres.auth.password and postgres.auth.existingSecret are set.\n\nThe password is read from postgres.auth.existingSecret; a value in\npostgres.auth.password is unused but is still stored in the Helm release record\n(`helm get values`). Remove one of them." -}}
{{- end -}}
{{- if not (or .Values.postgres.auth.password .Values.postgres.auth.existingSecret) -}}
{{- fail "\n\nRefusing to render: the bundled Postgres has no password.\n\npostgres.auth.password has no default, so no two installs share a database\npassword. Set one, for example:\n\n  --set postgres.auth.password=$(openssl rand -hex 32)\n\nor name a Secret you created (keeps the password out of the release record):\n\n  kubectl create secret generic nova-pg --from-literal=password=<password>\n  --set postgres.auth.existingSecret=nova-pg\n\nor set postgres.enabled=false and use externalDatabase.\n\nUPGRADING an existing install: set postgres.auth.password to the password the\ndatabase already has (`nova` if you never changed the old default). Postgres\napplies the password only when it first creates its data directory, so a new\nvalue would not change the database and the server could no longer log in.\n\nSee deploy/helm/novafabric/README.md." -}}
{{- end -}}
{{- end -}}
{{- end -}}
