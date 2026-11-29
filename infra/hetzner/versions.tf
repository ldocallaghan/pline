terraform {
  required_version = ">= 1.13.0"

  required_providers {
    hcloud = {
      source  = "hetznercloud/hcloud"
      version = "1.70.2"
    }
    random = {
      source  = "hashicorp/random"
      version = "3.8.1"
    }
  }

  # State holds the k3s join token. OpenTofu encrypts state and plan files
  # with a key derived from TF_VAR_state_passphrase, so a copied state file
  # does not expose it. Keep the passphrase in a password manager.
  encryption {
    key_provider "pbkdf2" "main" {
      passphrase = var.state_passphrase
    }
    method "aes_gcm" "main" {
      keys = key_provider.pbkdf2.main
    }
    state {
      method   = method.aes_gcm.main
      enforced = true
    }
    plan {
      method   = method.aes_gcm.main
      enforced = true
    }
  }
}

provider "hcloud" {
  token = var.hcloud_token
}
