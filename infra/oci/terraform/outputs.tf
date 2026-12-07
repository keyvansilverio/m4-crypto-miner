output "availability_domain" {
  description = "Availability Domain selecionado para a instância Control-Plane"
  value       = local.ad_name
}

output "deployment_mode" {
  description = "Modo de deploy ativo (micro_single ou ampere_single)"
  value       = var.deployment_mode
}

output "control_plane_public_ip" {
  description = "IP público da VM Control-Plane (Caddy + FastAPI)"
  value       = var.deployment_mode == "micro_single" ? oci_core_instance.control_micro[0].public_ip : oci_core_instance.control_ampere[0].public_ip
}

output "control_plane_private_ip" {
  description = "IP privado na VCN da VM Control-Plane"
  value       = var.deployment_mode == "micro_single" ? oci_core_instance.control_micro[0].private_ip : oci_core_instance.control_ampere[0].private_ip
}

output "ssh_command" {
  description = "Comando SSH para conectar na VM Control-Plane"
  value       = "ssh -i ~/.ssh/id_ed25519 ubuntu@${var.deployment_mode == "micro_single" ? oci_core_instance.control_micro[0].public_ip : oci_core_instance.control_ampere[0].public_ip}"
}

output "backup_bucket_name" {
  description = "Bucket Object Storage privado para backups criptografados do ledger SQLite"
  value       = oci_objectstorage_bucket.backups.name
}

output "object_storage_namespace" {
  description = "Namespace Object Storage da tenancy OCI"
  value       = data.oci_objectstorage_namespace.ns.namespace
}
