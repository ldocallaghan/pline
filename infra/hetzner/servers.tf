resource "random_password" "k3s_token" {
  length  = 48
  special = false
}

resource "hcloud_ssh_key" "admin" {
  name       = "${var.name}-admin"
  public_key = var.ssh_public_key
}

resource "hcloud_placement_group" "spread" {
  name = "${var.name}-spread"
  type = "spread"
}

# Edge node: k3s server, gateway for HTTP(S), NAT for the data nodes.
resource "hcloud_server" "edge" {
  name               = "${var.name}-1"
  server_type        = var.server_type
  image              = var.image
  location           = var.location
  ssh_keys           = [hcloud_ssh_key.admin.id]
  placement_group_id = hcloud_placement_group.spread.id
  firewall_ids       = [hcloud_firewall.edge.id]
  labels             = { role = "edge", app = var.name }

  public_net {
    ipv4_enabled = true
    ipv6_enabled = true
  }

  network {
    network_id = hcloud_network.main.id
    ip         = local.edge_private_ip
  }

  user_data = templatefile("${path.module}/templates/edge.yaml.tftpl", {
    k3s_version    = var.k3s_version
    k3s_token      = random_password.k3s_token.result
    private_ip     = local.edge_private_ip
    network_cidr   = hcloud_network.main.ip_range
    ssh_public_key = var.ssh_public_key
  })

  depends_on = [hcloud_network_subnet.nodes]

  lifecycle {
    ignore_changes = [user_data, image]
  }
}

# Data nodes: k3s agents with no public address.
resource "hcloud_server" "data" {
  count              = 2
  name               = "${var.name}-${count.index + 2}"
  server_type        = var.server_type
  image              = var.image
  location           = var.location
  ssh_keys           = [hcloud_ssh_key.admin.id]
  placement_group_id = hcloud_placement_group.spread.id
  labels             = { role = "data", app = var.name }

  public_net {
    ipv4_enabled = false
    ipv6_enabled = false
  }

  network {
    network_id = hcloud_network.main.id
    ip         = local.data_private_ips[count.index]
  }

  user_data = templatefile("${path.module}/templates/data.yaml.tftpl", {
    k3s_version    = var.k3s_version
    k3s_token      = random_password.k3s_token.result
    private_ip     = local.data_private_ips[count.index]
    server_ip      = local.edge_private_ip
    gateway_ip     = cidrhost(hcloud_network.main.ip_range, 1)
    ssh_public_key = var.ssh_public_key
  })

  depends_on = [hcloud_server.edge, hcloud_network_route.egress]

  lifecycle {
    ignore_changes = [user_data, image]
  }
}
