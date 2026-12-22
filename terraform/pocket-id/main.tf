provider "pocketid" {
  base_url  = var.base_url
  api_token = var.api_token
}

locals {
  # One entry per OIDC client. Gateway-protected apps use Envoy's default
  # /oauth2/callback (see cluster.routine.sh/oidc-credentials on the HTTPRoutes);
  # Grafana does OIDC itself. To add an app: create the oidc-<app> item in
  # 1Password, add it to the ExternalSecret in platform/pocket-id-clients, then
  # add a line here. See docs/pocket-id-clients.md.
  clients = {
    "alertmanager" = { name = "Alertmanager", host = "alertmanager", path = "/oauth2/callback" }
    "frigate" = { name = "Frigate", host = "frigate", path = "/oauth2/callback" }
    "garage" = { name = "Garage", host = "garage", path = "/oauth2/callback" }
    "grafana" = { name = "Grafana", host = "grafana", path = "/login/generic_oauth" }
    "longhorn" = { name = "Longhorn", host = "longhorn", path = "/oauth2/callback" }
    "paseo" = { name = "Paseo", host = "paseo", path = "/oauth2/callback" }
    "prometheus" = { name = "Prometheus", host = "prometheus", path = "/oauth2/callback" }
    "radarr" = { name = "Radarr", host = "radarr", path = "/oauth2/callback" }
    "sabnzbd" = { name = "SABnzbd", host = "nzb", path = "/oauth2/callback" }
    "sonarr" = { name = "Sonarr", host = "sonarr", path = "/oauth2/callback" }
    "sonarr-anime" = { name = "Sonarr Anime", host = "sonarr-anime", path = "/oauth2/callback" }
    "zwave" = { name = "Z-Wave JS UI", host = "zwave", path = "/oauth2/callback" }
  }

  credentials = jsondecode(var.client_credentials)
}

# Adopt clients that already exist in Pocket ID (their IDs are the ones in
# 1Password). Harmless once a client is in state.
import {
  for_each = local.clients
  to       = pocketid_client.this[each.key]
  id       = local.credentials[each.key].id
}

resource "pocketid_client" "this" {
  for_each = local.clients

  name          = each.value.name
  client_id     = local.credentials[each.key].id
  client_secret = local.credentials[each.key].secret

  callback_urls = ["https://${each.value.host}.${var.cluster_domain}${each.value.path}"]
  launch_url    = "https://${each.value.host}.${var.cluster_domain}"
}
