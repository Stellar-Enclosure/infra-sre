{{- define "baseline-java.image" -}}
{{- if ne "harbor.k8s.internal.egon.top/baseline-java/java" .Values.image.repository -}}
{{- fail "image.repository must be in the Baseline Java Harbor project" -}}
{{- end -}}
{{- if not (regexMatch "^sha256:[0-9a-f]{64}$" .Values.image.digest) -}}
{{- fail "image.digest must be a Harbor sha256 digest" -}}
{{- end -}}
{{ printf "%s@%s" .Values.image.repository .Values.image.digest | quote }}
{{- end -}}

{{- define "baseline-java.scope" -}}
{{- if eq .Release.Namespace "baseline-test" -}}
  {{- if not (and (eq .Values.dataNamespace "data-test") (eq .Values.pgInstance "pg-test") (eq .Values.redisInstance "redis-test") (eq .Values.rabbitInstance "rabbitmq-test") (eq .Values.rabbitVhost "app-test")) -}}
    {{- fail "baseline-test requires the stage-10 test instances" -}}
  {{- end -}}
{{- else if eq .Release.Namespace "baseline-prod" -}}
  {{- if not (and (eq .Values.dataNamespace "data-prod") (eq .Values.pgInstance "pg-app") (eq .Values.redisInstance "redis-prod") (eq .Values.rabbitInstance "rabbitmq-prod") (eq .Values.rabbitVhost "app-prod")) -}}
    {{- fail "baseline-prod requires the stage-10 production application instances" -}}
  {{- end -}}
  {{- if .Values.migration.fail -}}
    {{- fail "the migration fault injection is scoped to baseline-test" -}}
  {{- end -}}
{{- else -}}
  {{- fail "Baseline Java must render in baseline-test or baseline-prod" -}}
{{- end -}}
{{- end -}}

{{- define "baseline-java.selector" -}}
app.kubernetes.io/name: baseline-java
app.kubernetes.io/component: api
{{- end -}}

{{- define "baseline-java.pod-base" -}}
automountServiceAccountToken: false
imagePullSecrets:
  - name: {{ .Values.imagePullSecret | quote }}
nodeSelector:
  node-role.kubernetes.io/worker: ""
securityContext:
  runAsNonRoot: true
  runAsUser: 10001
  runAsGroup: 10001
  fsGroup: 10001
  seccompProfile:
    type: RuntimeDefault
volumes:
  - name: trust
    secret:
      secretName: internal-ca
      items:
        - key: ca.crt
          path: ca.crt
  - name: temp
    emptyDir:
      sizeLimit: 64Mi
{{- end -}}

{{- define "baseline-java.container-base" -}}
image: {{ include "baseline-java.image" . }}
imagePullPolicy: IfNotPresent
securityContext:
  allowPrivilegeEscalation: false
  readOnlyRootFilesystem: true
  capabilities:
    drop: [ALL]
volumeMounts:
  - name: trust
    mountPath: /etc/baseline/trust
    readOnly: true
  - name: temp
    mountPath: /tmp
{{- end -}}

{{- define "baseline-java.credentials" -}}
{{- $secret := .secret -}}
- name: {{ .prefix }}_USER
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: username
- name: {{ .prefix }}_PASSWORD
  valueFrom:
    secretKeyRef:
      name: {{ $secret | quote }}
      key: password
{{- end -}}
