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

{{- /* The image by digest only, so a moved tag can never change what runs. */ -}}
{{- define "mcallen.image" -}}
{{- $repository := .Values.image.repository -}}
{{- $digest := .Values.image.digest -}}
{{- if not (and (kindIs "string" $repository) $repository) -}}
{{- fail "image.repository must be set" -}}
{{- end -}}
{{- if not (and (kindIs "string" $digest) (regexMatch "^sha256:[0-9a-f]{64}$" (toString $digest))) -}}
{{- fail "image.digest must be sha256: and 64 lowercase hex characters" -}}
{{- end -}}
{{- printf "%s@%s" $repository $digest -}}
{{- end -}}

{{- /* App commit the pinned image was built from. */ -}}
{{- define "mcallen.sourceRevision" -}}
{{- $sha := .Values.image.sourceRevision -}}
{{- if not (and (kindIs "string" $sha) (regexMatch "^[0-9a-f]{40}$" (toString $sha))) -}}
{{- fail "image.sourceRevision must be a full 40 character lowercase commit SHA" -}}
{{- end -}}
{{- $sha -}}
{{- end -}}

{{- /* "true" when the weekly hours snapshot mount is on, empty when it is off. */ -}}
{{- define "mcallen.hoursEnabled" -}}
{{- $on := (.Values.hours | default dict).enabled -}}
{{- if not (kindIs "bool" $on) -}}
{{- fail "hours.enabled must be true or false" -}}
{{- end -}}
{{- if $on -}}true{{- end -}}
{{- end -}}

{{- define "mcallen.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mcallen.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
