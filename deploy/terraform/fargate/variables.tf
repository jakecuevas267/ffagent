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

variable "cpu" {
  type    = number
  default = 256
}

variable "memory" {
  type    = number
  default = 512
}

variable "architecture" {
  type    = string
  default = "X86_64"
  validation {
    condition     = contains(["X86_64", "ARM64"], var.architecture)
    error_message = "architecture must be X86_64 or ARM64 (the image is published for both)"
  }
}

variable "log_retention_days" {
  type    = number
  default = 30
}

variable "schedule_timezone" {
  type        = string
  default     = "America/New_York"
  description = "IANA zone the cron expressions are read in"
}

variable "schedules" {
  type = map(object({
    cron    = string
    command = list(string)
  }))
  description = "Scheduled runs. --dry-run writes the report to CloudWatch Logs; approvals wait for the UI or Discord."
  default = {
    waivers = { cron = "cron(0 9 ? * TUE *)", command = ["run", "waivers", "--dry-run"] }
    lineup  = { cron = "cron(0 9 ? * THU *)", command = ["run", "lineup", "--dry-run"] }
    audit   = { cron = "cron(0 10 ? * THU *)", command = ["run", "audit", "--dry-run"] }
    injury  = { cron = "cron(0 10 ? * SUN *)", command = ["run", "injury", "--dry-run"] }
  }
}

variable "service_desired_count" {
  type        = number
  default     = 0
  description = "Long-running tasks for the UI (Phase B); 0 keeps the slot without paying for it"
}

variable "service_command" {
  type        = list(string)
  default     = ["demo"]
  description = "Command for the service's task; becomes the UI server in Phase B"
}
