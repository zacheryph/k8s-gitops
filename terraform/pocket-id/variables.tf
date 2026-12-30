variable "base_url" {
  description = "Pocket ID URL reachable from the tofu runner pod (in-cluster Service)."
  type        = string
}

variable "api_token" {
  description = "Pocket ID API key (STATIC_API_KEY) with client permissions."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "op_service_account_token" {
  description = "1Password service account token with read/write on the vault below."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "op_vault" {
  description = "1Password vault holding the generated pocketid-<client> items."
  type        = string
  default     = "homelab-k8s"
}

variable "cluster_domain" {
  description = "Base domain apps are published under. Never committed; injected by Flux."
  type        = string
}

variable "legacy_client_ids" {
  description = <<-EOT
    Client IDs (not secrets) of clients that already exist in Pocket ID, keyed by
    client key. They are imported instead of created. Remove an entry once the
    client is in state; new clients never need one.
  EOT
  type        = map(string)
  default     = {}
}

variable "rotation" {
  description = "Bump a client's value to rotate its secret: new random secret written to 1Password, then to Pocket ID."
  type        = map(number)
  default     = {}
}
