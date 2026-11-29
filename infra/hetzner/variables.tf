variable "hcloud_token" {
  description = "Hetzner Cloud API token with read and write access. Set TF_VAR_hcloud_token; never write it to a file in the repository."
  type        = string
  sensitive   = true
}

variable "state_passphrase" {
  description = "Passphrase for state encryption, at least 16 characters. Set TF_VAR_state_passphrase."
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.state_passphrase) >= 16
    error_message = "Use a passphrase of at least 16 characters."
  }
}

variable "location" {
  description = "Hetzner location. nbg1 and hel1 are in the eu-central network zone."
  type        = string
  default     = "nbg1"
}

variable "server_type" {
  description = "Server type for all three nodes. cx23: 2 vCPU, 4 GB RAM, 40 GB NVMe."
  type        = string
  default     = "cx23"
}

variable "image" {
  description = "Operating system image."
  type        = string
  default     = "ubuntu-24.04"
}

variable "k3s_version" {
  description = "k3s release, pinned."
  type        = string
  default     = "v1.37.2+k3s1"
}

variable "admin_cidrs" {
  description = "Addresses allowed to reach SSH and the Kubernetes API on the edge node, for example [\"203.0.113.7/32\"]. Nothing else can reach them."
  type        = list(string)

  validation {
    condition     = length(var.admin_cidrs) > 0 && !contains(var.admin_cidrs, "0.0.0.0/0") && !contains(var.admin_cidrs, "::/0")
    error_message = "List at least one address, and do not open admin access to the whole internet."
  }
}

variable "ssh_public_key" {
  description = "Public key for the admin user on every node."
  type        = string
}

variable "name" {
  description = "Prefix for resource names."
  type        = string
  default     = "plumbline"
}
