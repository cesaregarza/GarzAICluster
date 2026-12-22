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

{{- define "mcallen.editionSelector" -}}
app.kubernetes.io/name: {{ include "mcallen.fullname" . }}-editions
app.kubernetes.io/component: web-preview
{{- end -}}

{{- /* Landlock on linux/amd64. Restrict outbound TCP before exec, including descendants. */ -}}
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
for port in (53, 443):
    rule = pair(connect_tcp, port)
    check(libc.syscall(add, fd, net_port, ctypes.byref(rule), 0))
check(libc.prctl(38, 1, 0, 0, 0))  # PR_SET_NO_NEW_PRIVS
check(libc.syscall(restrict, fd, 0))
os.close(fd)
with socket.socket() as probe:
    if probe.connect_ex(("127.0.0.1", 1)) != errno.EACCES:
        sys.exit("TCP restriction unverified")
print("Outbound TCP restricted to DNS and HTTPS, denied probe verified", flush=True)
os.execv(sys.executable, [sys.executable, "-IB", *sys.argv[1:]])
{{- end -}}
