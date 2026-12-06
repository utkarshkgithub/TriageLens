data "oci_objectstorage_namespace" "current" {
  compartment_id = var.compartment_ocid
}

resource "oci_core_vcn" "eval" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = ["10.73.0.0/16"]
  display_name   = var.name
  dns_label      = "tleval"
}

resource "oci_core_internet_gateway" "eval" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  display_name   = var.name
  enabled        = true
}

resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  route_rules {
    destination       = "0.0.0.0/0"
    network_entity_id = oci_core_internet_gateway.eval.id
  }
}

# Empty subnet security list: ingress is granted only by explicit NSG rules.
resource "oci_core_security_list" "empty" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  display_name   = "${var.name}-deny-default"
}

resource "oci_core_subnet" "runner" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.eval.id
  cidr_block                 = "10.73.1.0/24"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.empty.id]
  prohibit_public_ip_on_vnic = false
  display_name               = "${var.name}-runner"
}

resource "oci_core_network_security_group" "runner" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.eval.id
  display_name   = "${var.name}-runner"
}

resource "oci_core_network_security_group_security_rule" "ssh" {
  network_security_group_id = oci_core_network_security_group.runner.id
  direction                 = "INGRESS"
  protocol                  = "6"
  source                    = var.admin_cidr
  tcp_options {
    destination_port_range {
      min = 22
      max = 22
    }
  }
}

resource "oci_core_network_security_group_security_rule" "runner_egress" {
  network_security_group_id = oci_core_network_security_group.runner.id
  direction                 = "EGRESS"
  protocol                  = "all"
  destination               = "0.0.0.0/0"
}

resource "oci_core_instance" "runner" {
  availability_domain = var.availability_domain
  compartment_id      = var.compartment_ocid
  display_name        = "${var.name}-runner"
  shape               = var.runner_shape
  shape_config {
    ocpus         = var.runner_ocpus
    memory_in_gbs = var.runner_memory_gb
  }
  create_vnic_details {
    subnet_id        = oci_core_subnet.runner.id
    assign_public_ip = true
    nsg_ids          = [oci_core_network_security_group.runner.id]
  }
  source_details {
    source_type             = "image"
    source_id               = var.runner_image_ocid
    boot_volume_size_in_gbs = 100
  }
  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }
  metadata = {
    ssh_authorized_keys = var.ssh_public_key
    user_data = base64encode(templatefile("${path.module}/templates/runner.yaml.tftpl", {
      schedule        = var.schedule
      enable_schedule = var.enable_schedule
    }))
  }
  freeform_tags = { project = "TriageLens", purpose = "evaluation" }
}

resource "oci_objectstorage_bucket" "artifacts" {
  compartment_id = var.compartment_ocid
  namespace      = data.oci_objectstorage_namespace.current.namespace
  name           = "${var.name}-artifacts"
  access_type    = "NoPublicAccess"
  versioning     = "Enabled"
  storage_tier   = "Standard"
  freeform_tags  = { project = "TriageLens", purpose = "evaluation-evidence" }
  lifecycle {
    prevent_destroy = true
  }
}

resource "oci_identity_dynamic_group" "runner" {
  compartment_id = var.tenancy_ocid
  name           = "${var.name}-runner"
  description    = "Only the evaluation runner can write evaluation artifacts."
  matching_rule  = "ALL {instance.id = '${oci_core_instance.runner.id}'}"
}

resource "oci_identity_policy" "artifacts" {
  compartment_id = var.compartment_ocid
  name           = "${var.name}-artifact-writer"
  description    = "Create objects in one bucket, without read, overwrite, or delete permission."
  statements = [
    "Allow dynamic-group ${oci_identity_dynamic_group.runner.name} to manage objects in compartment id ${var.compartment_ocid} where all {target.bucket.name='${oci_objectstorage_bucket.artifacts.name}', request.permission='OBJECT_CREATE'}"
  ]
}
