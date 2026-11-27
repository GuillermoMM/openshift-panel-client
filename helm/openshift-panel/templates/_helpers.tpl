{{- define "openshift-panel.name" -}}
{{- .Chart.Name | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "openshift-panel.fullname" -}}
{{- printf "%s-%s" .Release.Name (include "openshift-panel.name" .) | trunc 63 | trimSuffix "-" -}}
{{- end -}}

{{- define "openshift-panel.labels" -}}
app.kubernetes.io/name: {{ include "openshift-panel.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}
