mock_provider "oci" {
  mock_data "oci_objectstorage_namespace" {
    defaults = { namespace = "evaluation-test" }
  }
}

variables {
  region              = "ap-mumbai-1"
  tenancy_ocid        = "ocid1.tenancy.oc1..test"
  compartment_ocid    = "ocid1.compartment.oc1..test"
  availability_domain = "test:AP-MUMBAI-1-AD-1"
  runner_image_ocid   = "ocid1.image.oc1.ap-mumbai-1.test"
  ssh_public_key      = "ssh-ed25519 AAAATEST"
  admin_cidr          = "203.0.113.10/32"
}

run "cpu_defaults" {
  command = plan
  assert {
    condition     = length(oci_core_instance.gpu) == 0 && length(oci_core_nat_gateway.gpu) == 0
    error_message = "Default evaluation must not allocate a GPU or NAT gateway."
  }
  assert {
    condition     = oci_core_network_security_group_security_rule.ssh.source == "203.0.113.10/32"
    error_message = "SSH must be restricted to the operator."
  }
  assert {
    condition     = oci_objectstorage_bucket.artifacts.access_type == "NoPublicAccess" && oci_objectstorage_bucket.artifacts.versioning == "Enabled"
    error_message = "Evidence bucket must be private and versioned."
  }
  assert {
    condition     = oci_core_instance.runner.instance_options[0].are_legacy_imds_endpoints_disabled
    error_message = "Legacy metadata endpoints must be disabled."
  }
  assert {
    condition     = strcontains(oci_identity_policy.artifacts.statements[0], "request.permission='OBJECT_CREATE'")
    error_message = "Runner must not receive overwrite or deletion privileges."
  }
}

run "private_gpu" {
  command = plan
  variables {
    enable_gpu     = true
    gpu_image_ocid = "ocid1.image.oc1.ap-mumbai-1.gpu"
    vllm_image     = "vllm/vllm-openai@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    model_revision = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
  }
  assert {
    condition     = !oci_core_instance.gpu[0].create_vnic_details[0].assign_public_ip
    error_message = "Inference server must not have a public IP."
  }
  assert {
    condition     = oci_core_network_security_group_security_rule.inference[0].source_type == "NETWORK_SECURITY_GROUP"
    error_message = "Inference ingress must come from the runner NSG."
  }
}

run "reject_unpinned_gpu" {
  command = plan
  variables {
    enable_gpu = true
  }
  expect_failures = [oci_core_instance.gpu]
}

run "reject_public_ssh" {
  command = plan
  variables {
    admin_cidr = "0.0.0.0/0"
  }
  expect_failures = [var.admin_cidr]
}
