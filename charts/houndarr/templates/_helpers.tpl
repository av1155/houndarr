{{/*
Expand the name of the chart.
*/}}
{{- define "houndarr.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
Truncated at 63 characters to respect DNS name limits.
*/}}
{{- define "houndarr.fullname" -}}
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

{{/*
Common labels applied to all resources.
Flux ends the chart version with "+<digest>", and a label can't hold a "+".
*/}}
{{- define "houndarr.labels" -}}
helm.sh/chart: {{ printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | quote }}
{{ include "houndarr.selectorLabels" . }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels used by matchLabels and service selectors.
*/}}
{{- define "houndarr.selectorLabels" -}}
app.kubernetes.io/name: {{ include "houndarr.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
The port Houndarr listens on: HOUNDARR_PORT from extraEnv, else 8877.
A HOUNDARR_PORT set through valueFrom can't be read here, so service.port has
to name it.
*/}}
{{- define "houndarr.containerPort" -}}
{{- $port := 8877 -}}
{{- range .Values.extraEnv -}}
{{- if eq .name "HOUNDARR_PORT" -}}
{{- $port = hasKey . "valueFrom" | ternary $.Values.service.port (.value | default 8877) -}}
{{- end -}}
{{- end -}}
{{- $port -}}
{{- end }}

{{/*
env.urlBase normalised the way Houndarr reads HOUNDARR_URL_BASE: a leading
slash added and one trailing slash dropped.  Empty when served from the root.
Fails the render with Houndarr's own message on any value Houndarr refuses
at start (_url_base_error in config.py); the pod would otherwise exit and
restart in a loop.  Keep the pattern equal to _URL_BASE_RE and the list
equal to _URL_BASE_RESERVED_SEGMENTS.
*/}}
{{- define "houndarr.urlBase" -}}
{{- $base := .Values.env.urlBase | default "" | toString | trimSuffix "/" -}}
{{- if $base -}}
{{- if not (hasPrefix "/" $base) -}}
{{- $base = printf "/%s" $base -}}
{{- end -}}
{{- $segments := rest (splitList "/" $base) -}}
{{- if or (not (regexMatch "^(?:/[A-Za-z0-9._~-]+)+$" $base)) (has "." $segments) (has ".." $segments) -}}
{{- fail (printf "HOUNDARR_URL_BASE must be a path such as '/houndarr' whose segments use only letters, digits, '.', '_', '~' and '-', got '%s'" $base) -}}
{{- end -}}
{{- $first := first $segments -}}
{{- $reserved := list "api" "docs" "login" "logout" "logs" "openapi.json" "settings" "setup" "static" -}}
{{- if has (lower $first) $reserved -}}
{{- fail (printf "HOUNDARR_URL_BASE '%s' starts with '/%s', which Houndarr already serves; use another prefix such as '/houndarr'" $base $first) -}}
{{- end -}}
{{- end -}}
{{- $base -}}
{{- end }}
