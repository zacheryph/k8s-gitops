variable "base_url" {
  description = "Pocket ID URL reachable from the tofu runner pod (in-cluster Service)."
  type        = string
}

variable "api_token" {
  description = "Pocket ID API key (STATIC_API_KEY) with client and group permissions."
  type        = string
  sensitive   = true
}

variable "cluster_domain" {
  description = "Base domain apps are published under. Never committed; injected by Flux."
  type        = string
}

variable "client_credentials" {
  description = <<-EOT
    JSON object keyed by client key (see local.clients): {"<key>": {"id": "...", "secret": "..."}}.
    Built by the pocket-id-clients-vars ExternalSecret from the oidc-<app> items in 1Password,
    so 1Password stays the source of truth for every client ID and secret.
  EOT
  type        = string
  sensitive   = true
}
