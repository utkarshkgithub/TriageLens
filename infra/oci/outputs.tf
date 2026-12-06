output "runner_public_ip" {
  value = oci_core_instance.runner.public_ip
}

output "runner_ocid" {
  value = oci_core_instance.runner.id
}

output "artifact_bucket" {
  value = oci_objectstorage_bucket.artifacts.name
}

output "artifact_namespace" {
  value = data.oci_objectstorage_namespace.current.namespace
}

output "private_inference_url" {
  value = var.enable_gpu ? "http://${oci_core_instance.gpu[0].private_ip}:8001/v1" : null
}
