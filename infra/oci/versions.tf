terraform {
  required_version = ">= 1.6.0, < 2.0.0"
  required_providers {
    oci = {
      source  = "oracle/oci"
      version = "~> 7.0"
    }
  }
}

provider "oci" {
  region = var.region
  # Credentials come from the operator's OCI configuration, never tfvars/user-data.
  config_file_profile = var.oci_profile
}
