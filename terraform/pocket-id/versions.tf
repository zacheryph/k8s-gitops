terraform {
  # `import` blocks with for_each need OpenTofu >= 1.7.
  required_version = ">= 1.7"
  required_providers {
    pocketid = {
      source = "pocket-id/pocketid"
      # Pin once the first plan has run and the provider version is known.
    }
  }
}
