{{- define "simboard.spinUid" -}}
{{- $uid := int .Values.spin.runAsUser -}}
{{- if lt $uid 1 -}}
{{- fail "set spin.runAsUser to an authorized numeric NERSC UID" -}}
{{- end -}}
{{- $uid -}}
{{- end -}}
