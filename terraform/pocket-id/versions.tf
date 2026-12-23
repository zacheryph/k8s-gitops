terraform {
  # Ephemeral resources and write-only attributes need OpenTofu >= 1.11
  # (the tf-runner image bundles it; the plan log prints the version).
  required_version = ">= 1.11"
  required_providers {
    pocketid = {
      source = "pocket-id/pocketid"
    }
    onepassword = {
      source = "1Password/onepassword"
    }
    random = {
      source = "hashicorp/random"
    }
    # Pin all three after the first init, once the versions in use are known.
  }
}
