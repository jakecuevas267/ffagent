variable "region" {
  type        = string
  description = "AWS region (the same one your SSM parameters live in)"
}

variable "name" {
  type    = string
  default = "ffagent"
}

variable "image" {
  type        = string
  description = "Container image, e.g. ghcr.io/<owner>/ffagent:latest (published by CI)"
}

variable "bundle_bucket" {
  type        = string
  description = "Bucket name from the bundle root's output"
}

variable "bundle_prefix" {
  type    = string
  default = "ffagent"
}

variable "ssm_prefix" {
  type    = string
  default = "/ffagent/"
}

variable "instance_type" {
  type        = string
  default     = "t4g.micro"
  description = "t4g.* is arm64 (cheapest); set architecture = \"x86_64\" for t3a.* and friends"
}

variable "architecture" {
  type    = string
  default = "arm64"
  validation {
    condition     = contains(["arm64", "x86_64"], var.architecture)
    error_message = "architecture must be arm64 or x86_64"
  }
}

variable "volume_gb" {
  type    = number
  default = 16
}
