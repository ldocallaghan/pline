# One private network. Only the edge node has public addresses. The two
# data nodes have none: they reach the internet through NAT on the edge
# node, and nothing on the internet can reach them.
resource "hcloud_network" "main" {
  name     = "${var.name}-net"
  ip_range = "10.0.0.0/16"
}

resource "hcloud_network_subnet" "nodes" {
  network_id   = hcloud_network.main.id
  type         = "cloud"
  network_zone = "eu-central"
  ip_range     = "10.0.1.0/24"
}

resource "hcloud_network_route" "egress" {
  network_id  = hcloud_network.main.id
  destination = "0.0.0.0/0"
  gateway     = local.edge_private_ip
}

locals {
  edge_private_ip  = "10.0.1.2"
  data_private_ips = ["10.0.1.3", "10.0.1.4"]
}
