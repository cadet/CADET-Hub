{{/*
Common labels. `component` is passed as (dict "root" $ "component" "keycloak").
*/}}
{{- define "cadet-hub.labels" -}}
app.kubernetes.io/name: cadet-hub-{{ .component }}
app.kubernetes.io/part-of: cadet-hub
app.kubernetes.io/instance: {{ .root.Release.Name }}
app.kubernetes.io/version: {{ .root.Chart.AppVersion | quote }}
app.kubernetes.io/managed-by: {{ .root.Release.Service }}
helm.sh/chart: {{ printf "%s-%s" .root.Chart.Name .root.Chart.Version }}
{{- end -}}

{{/*
The projects (groups) from cadetHub.projectsYaml, or else from cadetHub.projects.
*/}}
{{- define "cadet-hub.projects" -}}
{{- if .Values.cadetHub.projectsYaml -}}
{{- (fromYaml .Values.cadetHub.projectsYaml).projects | default dict | toYaml -}}
{{- else -}}
{{- .Values.cadetHub.projects | default dict | toYaml -}}
{{- end -}}
{{- end -}}

{{/*
Refuse to install without an explicit login method, and never with the dummy authenticator
without a password (anybody could log in as anybody). With Keycloak, the hub must use
generic-oauth and know its public URL.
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
{{- if .Values.cadetHub.keycloak.enabled -}}
{{- if ne (toString $auth) "generic-oauth" -}}
{{- fail "With cadetHub.keycloak.enabled, set jupyterhub.hub.config.JupyterHub.authenticator_class to generic-oauth." -}}
{{- end -}}
{{- if not (hasPrefix "https://" (toString .Values.cadetHub.keycloak.publicUrl)) -}}
{{- fail "Set cadetHub.keycloak.publicUrl to the hub's public https URL, e.g. https://jupyter2.cadet-web.de" -}}
{{- end -}}
{{- end -}}
{{- end -}}

{{/*
Keycloak realm, imported on Keycloak's first start (an existing realm is never overwritten;
change it in the admin console afterwards). ${CADET_HUB_CLIENT_SECRET} is replaced by Keycloak
from its environment.
*/}}
{{- define "cadet-hub.realm" -}}
{{- $kc := .Values.cadetHub.keycloak -}}
{{- $base := trimSuffix "/" (toString $kc.publicUrl) -}}
{{- $projects := include "cadet-hub.projects" . | fromYaml -}}
{{- $fullAdmin := $kc.fullAdminGroup | default "hub-superadmin" -}}
{{- $groups := list (dict "name" "admin") (dict "name" $fullAdmin) -}}
{{- range $name, $_ := $projects -}}
{{- if and (ne $name "admin") (ne $name $fullAdmin) -}}
{{- $groups = append $groups (dict "name" $name) -}}
{{- end -}}
{{- end -}}
{{- $groupsMapper := dict
      "name" "groups"
      "protocol" "openid-connect"
      "protocolMapper" "oidc-group-membership-mapper"
      "config" (dict
        "full.path" "false"
        "claim.name" "groups"
        "id.token.claim" "true"
        "access.token.claim" "true"
        "userinfo.token.claim" "true") -}}
{{- $client := dict
      "clientId" "jupyterhub"
      "name" "CADET-Hub"
      "enabled" true
      "protocol" "openid-connect"
      "publicClient" false
      "clientAuthenticatorType" "client-secret"
      "secret" "${CADET_HUB_CLIENT_SECRET}"
      "standardFlowEnabled" true
      "directAccessGrantsEnabled" false
      "implicitFlowEnabled" false
      "serviceAccountsEnabled" false
      "redirectUris" (list (printf "%s/hub/oauth_callback" $base) (printf "%s/hub/" $base))
      "webOrigins" (list $base)
      "attributes" (dict "post.logout.redirect.uris" (printf "%s/hub/*" $base))
      "protocolMappers" (list $groupsMapper) -}}
{{- $realm := dict
      "realm" ($kc.realm | default "cadet-hub")
      "displayName" "CADET-Hub"
      "enabled" true
      "sslRequired" "external"
      "registrationAllowed" false
      "resetPasswordAllowed" false
      "rememberMe" true
      "loginWithEmailAllowed" true
      "duplicateEmailsAllowed" false
      "bruteForceProtected" true
      "failureFactor" 10
      "passwordPolicy" "length(12) and notUsername"
      "groups" $groups
      "clients" (list $client) -}}
{{- if .Values.cadetHub.userManagement.enabled -}}
{{- /* User management: may create users, change group membership, lock and delete users, send invitation e-mails */ -}}
{{- $invite := dict
      "clientId" "cadet-hub-invite"
      "name" "CADET-Hub user management"
      "enabled" true
      "protocol" "openid-connect"
      "publicClient" false
      "clientAuthenticatorType" "client-secret"
      "secret" "${CADET_HUB_INVITE_CLIENT_SECRET}"
      "standardFlowEnabled" false
      "directAccessGrantsEnabled" false
      "implicitFlowEnabled" false
      "serviceAccountsEnabled" true -}}
{{- $serviceAccount := dict
      "username" "service-account-cadet-hub-invite"
      "enabled" true
      "serviceAccountClientId" "cadet-hub-invite"
      "clientRoles" (dict "realm-management" (list "manage-users" "view-users" "query-users" "query-groups")) -}}
{{- $_ := set $realm "clients" (append $realm.clients $invite) -}}
{{- $_ := set $realm "users" (list $serviceAccount) -}}
{{- end -}}
{{- with $kc.smtp -}}
{{- if .host -}}
{{- $_ := set $realm "smtpServer" (dict
      "host" .host
      "port" (toString (.port | default 587))
      "from" .from
      "fromDisplayName" (.fromDisplayName | default "CADET-Hub")
      "replyTo" (.replyTo | default "")
      "starttls" (toString (ne .starttls false))
      "ssl" "false"
      "auth" (toString (not (empty .user)))
      "user" (.user | default "")
      "password" "${CADET_HUB_SMTP_PASSWORD}") -}}
{{- end -}}
{{- end -}}
{{- toPrettyJson $realm -}}
{{- end -}}
