{{/*
Refuse to install without an explicit login method, and never with the dummy authenticator
without a password (anybody could log in as anybody).
*/}}
{{- define "cadet-hub.validate" -}}
{{- $hubConfig := ((.Values.jupyterhub).hub).config | default dict -}}
{{- $auth := ($hubConfig.JupyterHub | default dict).authenticator_class -}}
{{- if not $auth -}}
{{- fail "Set jupyterhub.hub.config.JupyterHub.authenticator_class (see helm/cadet-hub/README.md)." -}}
{{- end -}}
{{- if eq (toString $auth) "dummy" -}}
{{- if not ($hubConfig.DummyAuthenticator | default dict).password -}}
{{- fail "The dummy authenticator needs jupyterhub.hub.config.DummyAuthenticator.password; use it for local tests only." -}}
{{- end -}}
{{- end -}}
{{- end -}}
