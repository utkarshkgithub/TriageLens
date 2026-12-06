resource "oci_core_nat_gateway" "gpu" {
  count          = var.enable_gpu ? 1 : 0
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  display_name   = "${var.name}-gpu-egress"
}

resource "oci_core_route_table" "gpu" {
  count          = var.enable_gpu ? 1 : 0
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_nat_gateway.gpu[0].id
  }
}

resource "oci_core_subnet" "gpu" {
  count                      = var.enable_gpu ? 1 : 0
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.eval.id
  cidr_block                 = "10.73.2.0/24"
  route_table_id             = oci_core_route_table.gpu[0].id
  security_list_ids          = [oci_core_security_list.empty.id]
  prohibit_public_ip_on_vnic = true
  display_name               = "${var.name}-gpu"
}

resource "oci_core_network_security_group" "gpu" {
  count          = var.enable_gpu ? 1 : 0
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  display_name   = "${var.name}-gpu"
}

resource "oci_core_network_security_group_security_rule" "inference" {
  count                     = var.enable_gpu ? 1 : 0
  network_security_group_id = oci_core_network_security_group.gpu[0].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source_type               = "NETWORK_SECURITY_GROUP"
  source                    = oci_core_network_security_group.runner.id
  tcp_options {
    destination_port_range {
      min = 8001
      max = 8001
    }
  }
}

resource "oci_core_network_security_group_security_rule" "gpu_ssh" {
  count                     = var.enable_gpu ? 1 : 0
  network_security_group_id = oci_core_network_security_group.gpu[0].id
  direction                 = "INGRESS"
  protocol                  = "6"
  source_type               = "NETWORK_SECURITY_GROUP"
  source                    = oci_core_network_security_group.runner.id
  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}

resource "oci_core_network_security_group_security_rule" "gpu_egress" {
  count                     = var.enable_gpu ? 1 : 0
  network_security_group_id = oci_core_network_security_group.gpu[0].id
  direction                 = "EGRESS"
  protocol                  = "all"
  destination               = "0.0.0.0/0"
}

resource "oci_core_instance" "gpu" {
  count               = var.enable_gpu ? 1 : 0
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  shape               = var.gpu_shape
  display_name        = "${var.name}-gpu"
  create_vnic_details {
    subnet_id        = oci_core_subnet.gpu[0].id
    assign_public_ip = false
    nsg_ids          = [oci_core_network_security_group.gpu[0].id]
  }
  source_details {
    source_type             = "image"
    source_id               = var.gpu_image_ocid
    boot_volume_size_in_gbs = 200
  }
  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }
  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data = base64encode(templatefile("${path.module}/templates/gpu.yaml.tftpl", {
      image         = var.vllm_image
      model         = var.model_id
      revision      = var.model_revision
      max_model_len = var.model_max_len
    }))
  }
  lifecycle {
    precondition {
      condition     = var.gpu_image_ocid != "" && can(regex("^[A-Za-z0-9./:_-]+@sha256:[a-f0-9]{64}$", var.vllm_image)) && can(regex("^[a-f0-9]{40}$", var.model_revision))
      error_message = "GPU mode requires a GPU-ready image OCID, a digest-pinned vLLM image, and a model commit SHA."
    }
  }
  freeform_tags = { project = "TriageLens", purpose = "evaluation-inference" }
}
