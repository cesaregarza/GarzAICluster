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

{{- /* "true" when the deployment that reads the database's tables is on, empty when it is off. */ -}}
{{- define "mcallen.tablesEnabled" -}}
{{- $on := .Values.tables.enabled -}}
{{- if not (kindIs "bool" $on) -}}
{{- fail "tables.enabled must be true or false" -}}
{{- end -}}
{{- if $on -}}true{{- end -}}
{{- end -}}

{{- /* Fails unless value, the approved SHA-256 of a file, is well formed or empty. */ -}}
{{- define "mcallen.checkDigest" -}}
{{- if not (and (kindIs "string" .value) (regexMatch "^([0-9a-f]{64})?$" (toString .value))) -}}
{{- fail (printf "%s must be empty or 64 lowercase hex characters" .name) -}}
{{- end -}}
{{- end -}}

{{- define "mcallen.selectorLabels" -}}
app.kubernetes.io/name: {{ include "mcallen.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "mcallen.editionSelector" -}}
app.kubernetes.io/name: {{ include "mcallen.fullname" . }}-editions
app.kubernetes.io/component: web-preview
{{- end -}}

{{- define "mcallen.tablesSelector" -}}
app.kubernetes.io/name: {{ include "mcallen.fullname" . }}-tables
app.kubernetes.io/component: web
{{- end -}}

{{- /* The pods that get the visitors. No render may lead visitors to a deployment without pods. */ -}}
{{- define "mcallen.servedSelector" -}}
{{- $selectors := dict "mcallen" "mcallen.selectorLabels" "editions" "mcallen.editionSelector" "tables" "mcallen.tablesSelector" -}}
{{- $copies := dict "mcallen" .Values.replicaCount "editions" .Values.editions.replicaCount "tables" .Values.tables.replicaCount -}}
{{- $serve := toString .Values.serve -}}
{{- if not (hasKey $selectors $serve) -}}
{{- fail "serve must be mcallen, editions or tables" -}}
{{- end -}}
{{- if and (eq $serve "tables") (not (include "mcallen.tablesEnabled" .)) -}}
{{- fail "serve is tables, but tables.enabled is false" -}}
{{- end -}}
{{- if lt (int (get $copies $serve)) 1 -}}
{{- fail (printf "serve is %s, but that deployment has no copies" $serve) -}}
{{- end -}}
{{- include (get $selectors $serve) . -}}
{{- end -}}

{{- /*
Landlock on linux/amd64. Restrict outbound TCP before exec, including descendants. `ports` are the only ones that stay
open, on every host. `names` tells the log what they are for.
*/ -}}
{{- define "mcallen.restrictTCP" -}}
import ctypes, errno, os, socket, sys

if os.uname().machine != "x86_64":
    sys.exit("unsupported architecture")
libc = ctypes.CDLL(None)
def check(result):
    if result < 0:
        sys.exit("TCP restriction failed")
    return result

# x86_64 landlock_create_ruleset, landlock_add_rule, landlock_restrict_self.
create, add, restrict = 444, 445, 446
if libc.syscall(create, None, 0, 1) < 4:
    sys.exit("Landlock ABI 4 required")
connect_tcp, net_port = 2, 2
pair = ctypes.c_uint64 * 2
rules = pair(0, connect_tcp)
fd = check(libc.syscall(create, ctypes.byref(rules), ctypes.sizeof(rules), 0))
for port in ({{ join ", " .ports }}):
    rule = pair(connect_tcp, port)
    check(libc.syscall(add, fd, net_port, ctypes.byref(rule), 0))
check(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
check(libc.syscall(restrict, fd, 0))
os.close(fd)
with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", 1)) != errno.EACCES:
        sys.exit("TCP restriction unverified")
print("Outbound TCP restricted to {{ .names }}, denied probe verified", flush=True)
os.execv(sys.executable, [sys.executable, "-IB", *sys.argv[1:]])
{{- end -}}

{{- /* The services that are on, as JSON. jev works only on top of semantic. drive is the provider, or empty. */ -}}
{{- define "mcallen.services" -}}
{{- $semantic := .Values.semantic.enabled -}}
{{- if not (kindIs "bool" $semantic) -}}
{{- fail "semantic.enabled must be true or false" -}}
{{- end -}}
{{- $jev := (.Values.jev | default dict).enabled -}}
{{- if not (kindIs "bool" $jev) -}}
{{- fail "jev.enabled must be true or false" -}}
{{- end -}}
{{- $provider := (.Values.drive | default dict).provider -}}
{{- if not (has $provider (list "disabled" "google" "amazon")) -}}
{{- fail "drive.provider must be disabled, google or amazon" -}}
{{- end -}}
{{- $drive := ternary "" $provider (eq $provider "disabled") -}}
{{- dict "semantic" $semantic "jev" (and $semantic $jev) "drive" $drive | toJson -}}
{{- end -}}

{{- /* The site's public address, and the paths of its keys. */ -}}
{{- define "mcallen.siteSettings" -}}
{{- $on := include "mcallen.services" . | fromJson -}}
- name: PUBLIC_URL
  value: {{ .Values.site.publicUrl | quote }}
- name: ALLOWED_ORIGINS
  value: {{ .Values.site.allowedOrigins | quote }}
{{- if $on.semantic }}
# A file path only. The key itself never appears in env, values or config.
- name: VALLEY_TABLE_OPENAI_KEY_FILE
  value: "/var/run/secrets/valley-table/api-key"
{{- end }}
{{- if $on.jev }}
- name: VALLEY_TABLE_TYPESAFE_KEY_FILE
  value: "/var/run/secrets/valley-table-jev/api-key"
{{- end }}
{{- if $on.drive }}
- name: VALLEY_TABLE_DRIVE_PROVIDER
  value: {{ $on.drive | quote }}
- name: {{ if eq $on.drive "google" }}VALLEY_TABLE_GOOGLE_ISOCHRONES_KEY_FILE{{ else }}VALLEY_TABLE_AMAZON_LOCATION_KEY_FILE{{ end }}
  value: "/var/run/secrets/valley-table-drive/api-key"
{{- end }}
{{- end -}}

{{- /* The mounts and, below, the volumes of those keys. Empty when every service is off, else callers trim a line break. */ -}}
{{- define "mcallen.keyMounts" -}}
{{- $on := include "mcallen.services" . | fromJson }}
{{- if $on.semantic }}
- name: embeddings-key
  mountPath: /var/run/secrets/valley-table
  readOnly: true
{{- end }}
{{- if $on.jev }}
- name: jev-key
  mountPath: /var/run/secrets/valley-table-jev
  readOnly: true
{{- end }}
{{- if $on.drive }}
- name: drive-key
  mountPath: /var/run/secrets/valley-table-drive
  readOnly: true
{{- end }}
{{- end -}}

{{- define "mcallen.keyVolumes" -}}
{{- $on := include "mcallen.services" . | fromJson }}
{{- if $on.semantic }}
- name: embeddings-key
  secret:
    secretName: mcallen-embeddings
    defaultMode: 0440
    items:
      - key: api-key
        path: api-key
{{- end }}
{{- if $on.jev }}
- name: jev-key
  secret:
    secretName: mcallen-jev
    optional: true
    defaultMode: 288  # 0440, unambiguous in both YAML 1.1 and 1.2
    items:
      - key: api-key
        path: api-key
{{- end }}
{{- if $on.drive }}
- name: drive-key
  secret:
    secretName: {{ if eq $on.drive "google" }}mcallen-google-isochrones{{ else }}mcallen-amazon-location{{ end }}
    optional: true
    defaultMode: 288  # 0440
    items:
      - key: api-key
        path: api-key
{{- end }}
{{- end -}}
