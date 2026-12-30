provider "pocketid" {
  base_url  = var.base_url
  api_token = var.api_token
}

provider "onepassword" {
  service_account_token = var.op_service_account_token
}

locals {
  # One entry per OIDC client. Gateway-protected apps use Envoy's default
  # /oauth2/callback (see cluster.routine.sh/oidc-credentials on the HTTPRoutes);
  # Grafana does OIDC itself. To add an app, add a line here; the client, its
  # secret and the 1Password item are all created by the apply (docs/pocket-id-clients.md).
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
}

data "onepassword_vault" "k8s" {
  name = var.op_vault
}

# 1. Adopt clients that already exist (IDs from var.legacy_client_ids).
import {
  for_each = var.legacy_client_ids
  to       = pocketid_client.this[import.key]
  id       = import.value
}

resource "pocketid_client" "this" {
  for_each = local.clients

  name            = each.value.name
  client_id       = lookup(var.legacy_client_ids, each.key, null)
  generate_secret = false # secrets come from pocketid_client_secret below

  callback_urls = ["https://${each.value.host}.${var.cluster_domain}${each.value.path}"]
  launch_url    = "https://${each.value.host}.${var.cluster_domain}"
}

# 2. A fresh random secret per client. Ephemeral: it exists only during an
#    apply, never in plan or state, and is written once by the next step.
ephemeral "random_password" "secret" {
  for_each = local.clients
  length   = 48
  special  = false
}

# 3. 1Password gets the client ID (plain) and the secret (write-only) first, so
#    it is always the source of truth. Apps read pocketid-<key>/username and
#    /password through their ExternalSecrets.
resource "onepassword_item" "client" {
  for_each = local.clients

  vault    = data.onepassword_vault.k8s.uuid
  title    = "pocketid-${each.key}"
  category = "login"
  tags     = ["pocket-id", "managed-by-tofu"]

  username            = pocketid_client.this[each.key].id
  password_wo         = ephemeral.random_password.secret[each.key].result
  password_wo_version = lookup(var.rotation, each.key, 1)
}

# 4. Pocket ID gets whatever 1Password holds, read back ephemerally, so a
#    half-failed apply can never leave the two out of sync. A new secret is
#    added next to existing ones (create_before_destroy); secrets of imported
#    clients that Tofu does not track stay valid until revoked in Pocket ID.
ephemeral "onepassword_item" "client" {
  for_each = local.clients

  vault = data.onepassword_vault.k8s.uuid
  uuid  = onepassword_item.client[each.key].uuid
}

resource "pocketid_client_secret" "this" {
  for_each = local.clients

  client_id         = pocketid_client.this[each.key].id
  secret_wo         = ephemeral.onepassword_item.client[each.key].password
  secret_wo_version = tostring(lookup(var.rotation, each.key, 1))

  lifecycle {
    create_before_destroy = true
  }
}
