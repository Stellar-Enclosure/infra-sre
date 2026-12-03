{{- define "baseline-spa.config-content" -}}
window.CNPL_BASELINE_CONFIG = Object.freeze({{ dict "apiBase" .Values.apiBase "version" .Chart.AppVersion | toJson }});
{{- end -}}

{{- define "baseline-spa.config-name" -}}
{{- printf "baseline-spa-%s" (include "baseline-spa.config-content" . | sha256sum | trunc 12) -}}
{{- end -}}
