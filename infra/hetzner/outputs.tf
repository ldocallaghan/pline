output "edge_ipv4" {
  description = "Point the API and status DNS records here."
  value       = hcloud_server.edge.ipv4_address
}

output "edge_ipv6" {
  value = hcloud_server.edge.ipv6_address
}

output "ssh" {
  description = "SSH to the edge node. The data nodes are reached from there."
  value       = "ssh admin@${hcloud_server.edge.ipv4_address}"
}

output "kubeconfig" {
  description = "Copy the kubeconfig to this machine and point it at the edge node."
  value       = "ssh admin@${hcloud_server.edge.ipv4_address} sudo cat /etc/rancher/k3s/k3s.yaml | sed 's/127.0.0.1/${hcloud_server.edge.ipv4_address}/' > ~/.kube/plumbline.yaml"
}
