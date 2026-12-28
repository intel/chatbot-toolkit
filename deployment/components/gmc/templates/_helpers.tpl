{{/*
Expand the name of the chart.
*/}}
{{- define "gmc.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
We truncate at 63 chars because some Kubernetes name fields are limited to this (by the DNS naming spec).
If release name contains chart name it will be used as a full name.
*/}}
{{- define "gmc.fullname" -}}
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
Create chart name and version as used by the chart label.
*/}}
{{- define "gmc.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "gmc.labels" -}}
helm.sh/chart: {{ include "gmc.chart" . }}
{{ include "gmc.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "gmc.selectorLabels" -}}
app.kubernetes.io/name: {{ include "gmc.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "gmc.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "gmc.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}


{{/*
Common labels for manifests with deployment name as an argument
*/}}
{{- define "manifest.labels" -}}
{{- $deploymentName := index . 0 -}}
{{- $context := index . 1 -}}
helm.sh/chart: {{ printf "%s-%s" $deploymentName $context.Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
app.kubernetes.io/name: {{ $deploymentName }}
app.kubernetes.io/instance: {{ $deploymentName }}
app.kubernetes.io/version: {{ $context.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ $context.Release.Service }}
{{- end }}


{{/*
Selector labels for manifests with deployment name as an argument
*/}}
{{- define "manifest.selectorLabels" -}}
{{- $deploymentName := index . 0 -}}
{{- $context := index . 1 -}}
app.kubernetes.io/name: {{ $deploymentName }}
app.kubernetes.io/instance: {{ $deploymentName }}
{{- end }}


{{/*
Generic pod label definition
*/}}
{{- define "manifest.podLabels" -}}
{{- $deploymentName := index . 0 -}}
{{- $context := index . 1 -}}
labels:
  {{- include "manifest.selectorLabels" (list $deploymentName $context) | nindent 2 }}
{{- end }}


{{/*
Helper placeholder for image pull secrets
*/}}
{{- define "gmc.imagePullSecrets" -}}
{{- if .Values.imagePullSecrets }}
      imagePullSecrets:
        {{- range .Values.imagePullSecrets }}
          - name: {{ .name }}
        {{- end }}
      {{- end }}
{{- end }}



{{/*
Helper for adding environment variables
*/}}
    {{- define "manifest.addEnvsAndEnvFile" -}}
    {{- $deploymentName := index . 0 -}}
    {{- $context := index . 1 -}}
    {{- $imageKey := index $context.Values.images $deploymentName -}}
    {{- if $imageKey.envs }}
        {{- range $key, $value := $imageKey.envs }}
            {{- $key | nindent 0 }}: {{ $value | quote }}
        {{- end -}}
    {{- end -}}
{{- end -}}

{{- /*
  Retrieves resource values based on the provided filename and values.
*/ -}}
{{- define "manifest.getResource" -}}
{{- $filename := index . 0 -}}
{{- $defaultValues := fromYaml (index . 1) -}}
{{- $values := index . 2 -}}

{{- if and ($values.services) (index $values "services" $filename) (index $values "services" $filename "resources") }}
  {{- $defaultValues = index $values "services" $filename "resources" }}
{{- end -}}

{{- $defaultValues | toYaml }}
{{- end -}}

{{- /*
  Retrieves replica values based on the provided filename and values.
*/ -}}
{{- define "getReplicas" -}}
{{- $filename := index . 0 -}}
{{- $values := index . 1 -}}

{{- if and ($values.services) (index $values "services" $filename) (index $values "services" $filename "replicas") }}
  {{- index $values "services" $filename "replicas" }}
{{- end -}}
{{- end -}}


{{- define "manifest.image" -}}
{{- $filename := index . 0 -}}
{{- $values := index . 1 -}}
{{- printf "%s/%s:%s" (index $values "images" $filename "repository") (index $values "images" $filename "image") (index $values "images" $filename "tag") -}}
{{- end -}}

{{/*
ServiceMonitor document for a usvc manifest, rendered when monitoring is
enabled. The controller applies it into the pipeline namespace with an owner-ref
(GC with the step), so a monitor exists exactly for the steps a pipeline
deploys and is removed with the GMConnector. It selects on the Service's own
instance label and reads its named port.
Usage: {{- include "manifest.serviceMonitor" (list .filename "<port-name>" .) }}
*/}}
{{- define "manifest.serviceMonitor" -}}
{{- $deploymentName := index . 0 -}}
{{- $portName := index . 1 -}}
{{- $context := index . 2 -}}
{{- if $context.Values.monitoring.enabled }}
---
apiVersion: monitoring.coreos.com/v1
kind: ServiceMonitor
metadata:
  name: {{ $deploymentName }}
  labels:
    {{- include "manifest.labels" (list $deploymentName $context) | nindent 4 }}
    release: {{ $context.Release.Name }}
spec:
  selector:
    matchLabels:
      app.kubernetes.io/instance: {{ $deploymentName }}
  endpoints:
  - port: {{ $portName | quote }}
{{- end }}
{{- end -}}

{{/*
Init container that waits for balloons DaemonSet to be ready
Usage: {{ include "manifest.balloons.initContainer" . }}
*/}}
{{- define "manifest.balloons.initContainer" -}}
{{- if .Values.balloons.enabled }}
- name: wait-for-balloons
  image: {{ include "manifest.image" (list "init-container" .Values) }}
  securityContext:
    allowPrivilegeEscalation: false
    capabilities:
      drop:
        - ALL
  command:
    - /bin/sh
    - -c
    - |
      set -e
      echo "Waiting for all {{ .Values.balloons.chart_name }} DaemonSet pods to be ready..."
      SECONDS=0
      TIMEOUT={{ .Values.balloons.wait_timeout | default 300 }}
      while true; do
        DESIRED=$(kubectl get daemonset {{ .Values.balloons.chart_name }} -n {{ .Values.balloons.namespace }} -o jsonpath="{.status.desiredNumberScheduled}")
        READY=$(kubectl get daemonset {{ .Values.balloons.chart_name }} -n {{ .Values.balloons.namespace }} -o jsonpath="{.status.numberReady}")
        if [ "$DESIRED" = "$READY" ] && [ "$DESIRED" != "" ]; then
          echo "All pods ready: $READY/$DESIRED"
          break
        fi
        if [ "$SECONDS" -ge "$TIMEOUT" ]; then
          echo "Timeout waiting for all pods to be ready ($READY/$DESIRED)"
          exit 1
        fi
        echo "Waiting... ($READY/$DESIRED ready)"
        sleep 5
      done
  resources:
    requests:
      cpu: 10m
      memory: 32Mi
    limits:
      cpu: 100m
      memory: 128Mi
{{- end -}}
{{- end -}}

{{- /*
A guard's ScaledObject: KEDA scales the scanner deployment on its mean request
latency over 1m, desired = ceil(latency / hpa.averageValue). Not with bearer auth
(OpenShift): the guards then keep their replicas.
Args: (list filename name deployment service scaleUpWindowSeconds .)
*/}}
{{- define "manifest.guardScaledObject" -}}
{{- $filename := index . 0 }}{{- $name := index . 1 }}{{- $deployment := index . 2 }}
{{- $service := index . 3 }}{{- $upWindow := index . 4 }}{{- $ := index . 5 }}
{{- if and $.Values.hpa_enabled (not $.Values.keda.prometheus.bearerAuth) }}
{{- $hpa := (index ($.Values.services | default dict) $filename | default dict).hpa | default dict }}
{{- $sel := printf `service="%s",namespace="%s",handler!~"/metrics|/v1/health_check|none"` $service ($.Values.namespace | default "chatqna") }}
apiVersion: keda.sh/v1alpha1
kind: ScaledObject
metadata:
  name: {{ $name }}
  labels:
  {{- include "manifest.labels" (list $filename $) | nindent 4 }}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: {{ $deployment }}
  minReplicaCount: {{ $hpa.minReplicas | default 1 }}
  maxReplicaCount: {{ $hpa.maxReplicas | default 3 }}
  advanced:
    horizontalPodAutoscalerConfig:
      behavior:
      {{- if $hpa.behavior }}
        {{- toYaml $hpa.behavior | nindent 8 }}
      {{- else }}
        scaleDown:
          stabilizationWindowSeconds: 60
          policies:
          - type: Percent
            value: 25
            periodSeconds: 60
          - type: Pods
            value: 1
            periodSeconds: 60
        scaleUp:
          selectPolicy: Max
          stabilizationWindowSeconds: {{ $upWindow }}
          policies:
          - type: Percent
            value: 50
            periodSeconds: 60
          - type: Pods
            value: 1
            periodSeconds: 60
      {{- end }}
  triggers:
  - type: prometheus
    name: request-latency
    metricType: AverageValue
    metadata:
      serverAddress: {{ required "keda.prometheus.serverAddress is required with hpa_enabled" $.Values.keda.prometheus.serverAddress | quote }}
      query: {{ printf `avg(rate(http_request_duration_seconds_sum{%[1]s}[1m])) / (0.001 + avg(rate(http_request_duration_seconds_count{%[1]s}[1m])))` $sel | quote }}
      threshold: {{ $hpa.averageValue | default 1 | toString | quote }}
{{- end }}
{{- end }}
