{{/* Chart helper templates */}}

{{- define "ikea-scraper.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/*
Fully qualified app name: "<release>-<chart>", or just the release name when it
already contains the chart name (e.g. release "ikea-scraper").
*/}}
{{- define "ikea-scraper.fullname" -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if contains $name .Release.Name -}}
{{- .Release.Name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/* Name of the GUI Deployment and Service (a DNS label: max 63 chars). */}}
{{- define "ikea-scraper.guiFullname" -}}
{{- printf "%s-gui" (include "ikea-scraper.fullname" . | trunc 59 | trimSuffix "-") -}}
{{- end -}}

{{- define "ikea-scraper.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{/* Common labels. */}}
{{- define "ikea-scraper.labels" -}}
helm.sh/chart: {{ include "ikea-scraper.chart" . }}
app.kubernetes.io/name: {{ include "ikea-scraper.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{/*
Selector labels of a component ("scanner" or "gui"). Deployment selectors are
immutable: never change them.
Usage: include "ikea-scraper.selectorLabels" (list $ "scanner")
*/}}
{{- define "ikea-scraper.selectorLabels" -}}
{{- $root := index . 0 -}}
app.kubernetes.io/name: {{ include "ikea-scraper.name" $root }}
app.kubernetes.io/instance: {{ $root.Release.Name }}
app.kubernetes.io/component: {{ index . 1 }}
{{- end -}}

{{- define "ikea-scraper.serviceAccountName" -}}
{{- if .Values.serviceAccount.create -}}
{{- default (printf "%s-sa" (include "ikea-scraper.fullname" .)) .Values.serviceAccount.name -}}
{{- else -}}
{{- default "default" .Values.serviceAccount.name -}}
{{- end -}}
{{- end -}}

{{/* Image of the scanner and (unless overridden) of the GUI. */}}
{{- define "ikea-scraper.image" -}}
{{- printf "%s:%s" .Values.image.repository (.Values.image.tag | default .Chart.AppVersion | toString) -}}
{{- end -}}

{{- define "ikea-scraper.guiImage" -}}
{{- $repository := .Values.gui.image.repository | default .Values.image.repository -}}
{{- $tag := .Values.gui.image.tag | default .Values.image.tag | default .Chart.AppVersion -}}
{{- printf "%s:%s" $repository ($tag | toString) -}}
{{- end -}}

{{/* Grace period of the scanner pod (seconds). */}}
{{- define "ikea-scraper.gracePeriod" -}}
{{- if kindIs "invalid" .Values.terminationGracePeriodSeconds -}}
30
{{- else -}}
{{- .Values.terminationGracePeriodSeconds | int64 -}}
{{- end -}}
{{- end -}}

{{/*
String form of a value of the `env` maps. Helm reads numbers of values files
as float64 and would print 3600000 as "3.6e+06": integral numbers are rendered
as integers, other numbers as they are, booleans as true/false and lists
joined with commas.
*/}}
{{- define "ikea-scraper.envString" -}}
{{- $value := . -}}
{{- if kindIs "bool" $value -}}
{{- ternary "true" "false" $value -}}
{{- else if kindIs "float64" $value -}}
{{- if eq $value (floor $value) -}}
{{- $value | int64 | toString -}}
{{- else -}}
{{- $value | toString -}}
{{- end -}}
{{- else if kindIs "slice" $value -}}
{{- $items := list -}}
{{- range $value -}}
{{- $items = append $items (include "ikea-scraper.envString" .) -}}
{{- end -}}
{{- join "," $items -}}
{{- else if kindIs "map" $value -}}
{{- fail "env values must be strings, numbers, booleans or lists" -}}
{{- else if kindIs "invalid" $value -}}
{{- "" -}}
{{- else -}}
{{- $value | toString -}}
{{- end -}}
{{- end -}}

{{/* Keys of the env maps that only the GUI reads (src/gui_auth.py). */}}
{{- define "ikea-scraper.isGuiKey" -}}
{{- if or (hasPrefix "OAUTH_" .) (hasPrefix "SESSION_" .) (eq . "GUI_TRUSTED_ORIGINS") -}}true{{- end -}}
{{- end -}}

{{/*
Render an env map as EnvVar list entries (no leading newline).
Arguments (dict):
  values  the map
  source  its name, for error messages ("env" or "gui.env")
  target  "scanner" or "gui"
  skip    keys to leave out
Rules: null values are skipped; PORT and DB_PATH are set by the chart;
secrets never go into the pod spec in plain text; the GUI settings of
src/gui_auth.py (OAUTH_*, SESSION_*, GUI_TRUSTED_ORIGINS) are passed to the GUI
only (and skipped when empty, so they cannot shadow the GUI Secret).
*/}}
{{- define "ikea-scraper.renderEnv" -}}
{{- $managed := dict "PORT" "containerPort / gui.port" "DB_PATH" "db.pvc.mountPath and db.fileName" "FORWARDED_ALLOW_IPS" "gui.forwardedAllowIps" -}}
{{- $secrets := dict "TELEGRAM_BOT_TOKEN" "secret.name or secret.botToken" "ADMIN_TOKEN" "gui.secrets.adminToken or gui.existingSecret" "SECRET_KEY" "gui.secrets.secretKey or gui.existingSecret" "OAUTH_CLIENT_SECRET" "gui.secrets.oauthClientSecret or gui.existingSecret" -}}
{{- $entries := list -}}
{{- range $key, $value := .values -}}
{{- if and (not (kindIs "invalid" $value)) (not (has $key $.skip)) -}}
{{- $string := include "ikea-scraper.envString" $value -}}
{{- if hasKey $managed $key -}}
{{- fail (printf "%s.%s is set by the chart: configure it with %s" $.source $key (get $managed $key)) -}}
{{- else if hasKey $secrets $key -}}
{{- if $string -}}
{{- fail (printf "%s.%s would put a secret in plain text into the pod spec: use %s" $.source $key (get $secrets $key)) -}}
{{- end -}}
{{- else if include "ikea-scraper.isGuiKey" $key -}}
{{- if and (eq $.target "gui") (ne $string "") -}}
{{- $entries = append $entries (printf "- name: %s\n  value: %s" $key ($string | quote)) -}}
{{- end -}}
{{- else -}}
{{- $entries = append $entries (printf "- name: %s\n  value: %s" $key ($string | quote)) -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- join "\n" $entries -}}
{{- end -}}

{{/* Name of the Secret holding the Telegram bot token. */}}
{{- define "ikea-scraper.botSecretName" -}}
{{- .Values.secret.name | default (printf "%s-telegram" (include "ikea-scraper.fullname" .)) -}}
{{- end -}}

{{/* "true" when the chart creates the bot token Secret. */}}
{{- define "ikea-scraper.createBotSecret" -}}
{{- if or .Values.secret.create (and .Values.secret.botToken (not .Values.secret.name)) -}}true{{- end -}}
{{- end -}}

{{/* "true" when the scanner reads TELEGRAM_BOT_TOKEN from a Secret. */}}
{{- define "ikea-scraper.useBotSecret" -}}
{{- if or (include "ikea-scraper.createBotSecret" .) .Values.secret.name -}}true{{- end -}}
{{- end -}}

{{/* Name of the Secret with the GUI credentials. */}}
{{- define "ikea-scraper.guiSecretName" -}}
{{- .Values.gui.existingSecret | default (printf "%s-gui-secret" (include "ikea-scraper.fullname" .)) -}}
{{- end -}}

{{/* "true" when the chart creates the GUI Secret. */}}
{{- define "ikea-scraper.createGuiSecret" -}}
{{- if and .Values.gui.enabled (not .Values.gui.existingSecret) -}}true{{- end -}}
{{- end -}}

{{/* "true" when gui.secrets configure an OAuth provider. */}}
{{- define "ikea-scraper.guiOAuth" -}}
{{- $secrets := .Values.gui.secrets | default dict -}}
{{- if or $secrets.oauthClientId $secrets.oauthServerMetadataUrl $secrets.oauthAuthorizeUrl -}}true{{- end -}}
{{- end -}}

{{/* Path of the SQLite DB inside both containers. */}}
{{- define "ikea-scraper.dbPath" -}}
{{- printf "%s/%s" (.Values.db.pvc.mountPath | default "/app/data" | trimSuffix "/") (.Values.db.fileName | default "ikea_tracker.db") -}}
{{- end -}}

{{/* Claim name of the DB volume. */}}
{{- define "ikea-scraper.dbClaimName" -}}
{{- .Values.db.pvc.existingClaim | default (printf "%s-data" (include "ikea-scraper.fullname" .)) -}}
{{- end -}}

{{/* Backend of the GUI routes (Ingress, HTTPRoute) as YAML (use with fromYaml). */}}
{{- define "ikea-scraper.guiBackend" -}}
{{- if not .Values.gui.enabled -}}
{{- fail "a route exposes the GUI but gui.enabled is false" -}}
{{- end -}}
name: {{ include "ikea-scraper.guiFullname" . }}
port: {{ .Values.gui.port | default 8081 | int64 }}
{{- end -}}

{{/* Scanner pod affinity: custom, or "prefer the GUI's node" when the GUI runs. */}}
{{- define "ikea-scraper.scannerAffinity" -}}
{{- if .Values.affinity -}}
{{- toYaml .Values.affinity -}}
{{- else if and .Values.gui.enabled .Values.gui.colocateWithScanner -}}
podAffinity:
  preferredDuringSchedulingIgnoredDuringExecution:
    - weight: 100
      podAffinityTerm:
        labelSelector:
          matchLabels:
            {{- include "ikea-scraper.selectorLabels" (list . "gui") | nindent 12 }}
        topologyKey: kubernetes.io/hostname
{{- end -}}
{{- end -}}

{{/* GUI pod affinity: custom, or required co-location with the scanner. */}}
{{- define "ikea-scraper.guiAffinity" -}}
{{- if .Values.gui.affinity -}}
{{- toYaml .Values.gui.affinity -}}
{{- else if .Values.gui.colocateWithScanner -}}
podAffinity:
  requiredDuringSchedulingIgnoredDuringExecution:
    - labelSelector:
        matchLabels:
          {{- include "ikea-scraper.selectorLabels" (list . "scanner") | nindent 10 }}
      topologyKey: kubernetes.io/hostname
{{- end -}}
{{- end -}}
