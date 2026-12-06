variable "region" {
  type        = string
  description = "OCI region with available capacity. Required; no region is assumed."
}

variable "oci_profile" {
  type    = string
  default = "DEFAULT"
}

variable "tenancy_ocid" {
  type = string
}

variable "compartment_ocid" {
  type        = string
  description = "Existing compartment dedicated to evaluation."
}

variable "availability_domain" {
  type        = string
  description = "Full availability-domain name, not a numeric index."
}

variable "runner_image_ocid" {
  type        = string
  description = "Pinned Ubuntu 24.04 image OCID matching the CPU shape architecture."
}

variable "ssh_public_key" {
  type = string
  validation {
    condition     = can(regex("^ssh-(ed25519|rsa) ", var.ssh_public_key))
    error_message = "Provide an OpenSSH public key, never a private key."
  }
}

variable "admin_cidr" {
  type        = string
  description = "Operator's public IPv4 /32 allowed to SSH to the runner."
  validation {
    condition     = can(cidrnetmask(var.admin_cidr)) && endswith(var.admin_cidr, "/32")
    error_message = "SSH ingress must be restricted to one IPv4 /32."
  }
}

variable "name" {
  type    = string
  default = "triagelens-eval"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,24}$", var.name))
    error_message = "Use 3-25 lowercase letters, digits, and hyphens."
  }
}

variable "runner_shape" {
  type    = string
  default = "VM.Standard.A1.Flex"
  validation {
    condition     = contains(["VM.Standard.A1.Flex", "VM.Standard.E4.Flex", "VM.Standard.E5.Flex"], var.runner_shape)
    error_message = "Choose a supported flexible CPU shape."
  }
}

variable "runner_ocpus" {
  type    = number
  default = 2
  validation {
    condition     = var.runner_ocpus >= 1 && var.runner_ocpus <= 8
    error_message = "Runner OCPUs must be between 1 and 8."
  }
}

variable "runner_memory_gb" {
  type    = number
  default = 12
  validation {
    condition     = var.runner_memory_gb >= 6 && var.runner_memory_gb <= 64
    error_message = "Runner memory must be between 6 and 64 GB."
  }
}

variable "enable_gpu" {
  type        = bool
  default     = false
  description = "Opt in to a separately billed private GPU server and NAT gateway."
}

variable "gpu_shape" {
  type        = string
  default     = "VM.GPU.A10.1"
  description = "Validate regional quota/capacity and model memory before applying."
}

variable "gpu_image_ocid" {
  type        = string
  default     = ""
  description = "Pinned x86 GPU image with working NVIDIA driver, Docker, NVIDIA Container Toolkit."
}

variable "vllm_image" {
  type        = string
  default     = ""
  description = "GPU mode requires an immutable vllm/vllm-openai image reference including @sha256."
}

variable "model_id" {
  type    = string
  default = "Qwen/Qwen3-8B-AWQ"
  validation {
    condition     = can(regex("^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$", var.model_id))
    error_message = "Model must be an owner/name identifier."
  }
}

variable "model_revision" {
  type        = string
  default     = ""
  description = "GPU mode requires an immutable Hugging Face commit SHA."
}

variable "model_max_len" {
  type    = number
  default = 16384
  validation {
    condition     = var.model_max_len >= 1024 && var.model_max_len <= 32768 && floor(var.model_max_len) == var.model_max_len
    error_message = "Model context length must be an integer between 1024 and 32768."
  }
}

variable "enable_schedule" {
  type        = bool
  default     = false
  description = "Opt in to unattended runs after installing code, dataset, config and runtime credentials."
}

variable "schedule" {
  type    = string
  default = "Sun *-*-* 03:00:00 UTC"
  validation {
    condition     = !strcontains(var.schedule, "\n") && !strcontains(var.schedule, "\r")
    error_message = "Schedule must be a single systemd OnCalendar expression."
  }
}
