{{- define "mcallen.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "mcallen.fullname" -}}
{{- $name := default .Chart.Name .Values.nameOverride -}}
{{- if .Values.fullnameOverride -}}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" -}}
{{- else if eq .Release.Name $name -}}
{{- $name | trunc 63 | trimSuffix "-" -}}
{{- else -}}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" -}}
{{- end -}}
{{- end -}}

{{- define "mcallen.labels" -}}
app.kubernetes.io/name: {{ include "mcallen.name" . }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version | replace "+" "_" }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- /*
App commit the runtime files were copied from. promote.py writes SOURCE as one
40 character lowercase SHA and a newline. Anything else fails the render.
*/ -}}
{{- define "mcallen.sourceRevision" -}}
{{- $raw := .Files.Get "SOURCE" -}}
{{- $sha := trimSuffix "\n" $raw -}}
{{- if or (ne $raw (printf "%s\n" $sha)) (not (regexMatch "^[0-9a-f]{40}$" $sha)) -}}
{{- fail "helm/mcallen/SOURCE must hold one 40 character lowercase commit SHA and a newline" -}}
{{- end -}}
{{- $sha -}}
{{- end -}}

{{- /*
"true" when the weekly hours snapshot mount is on, empty when it is off. Fails
the render unless hours.enabled is a boolean, and when it is on while the
promoted server.py predates --hours-snapshot and would exit on the flag.
*/ -}}
{{- define "mcallen.hoursEnabled" -}}
{{- $on := (.Values.hours | default dict).enabled -}}
{{- if not (kindIs "bool" $on) -}}
{{- fail "hours.enabled must be true or false" -}}
{{- end -}}
{{- if and $on (not (contains "--hours-snapshot" (.Files.Get "site/server.py"))) -}}
{{- fail "hours.enabled needs a promoted app commit whose site/server.py accepts --hours-snapshot" -}}
{{- end -}}
{{- if $on -}}true{{- end -}}
{{- end -}}

{{- define "mcallen.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mcallen.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
