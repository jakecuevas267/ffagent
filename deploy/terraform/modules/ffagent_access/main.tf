# What any ffagent host needs and nothing more: read the secrets under one SSM prefix (decrypting
# through SSM only) and, when a bundle bucket is given, read the config bundle from it.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.40"
    }
  }
}

variable "name" {
  type        = string
  description = "Policy name"
}

variable "role_name" {
  type        = string
  description = "IAM role the policy is attached to"
}

variable "ssm_prefix" {
  type        = string
  default     = "/ffagent/"
  description = "Parameter Store prefix the secrets live under (see docs/CREDENTIALS.md)"
}

variable "bundle_bucket_arn" {
  type        = string
  default     = ""
  description = "ARN of the config bundle bucket; empty for no bundle access"
}

data "aws_caller_identity" "this" {}
data "aws_region" "this" {}

data "aws_iam_policy_document" "this" {
  statement {
    sid       = "ReadSecrets"
    actions   = ["ssm:GetParameter", "ssm:GetParameters", "ssm:GetParametersByPath"]
    resources = ["arn:aws:ssm:${data.aws_region.this.name}:${data.aws_caller_identity.this.account_id}:parameter${var.ssm_prefix}*"]
  }

  statement {
    sid       = "DecryptThroughSsmOnly"
    actions   = ["kms:Decrypt"]
    resources = ["arn:aws:kms:${data.aws_region.this.name}:${data.aws_caller_identity.this.account_id}:key/*"]
    condition {
      test     = "StringEquals"
      variable = "kms:ViaService"
      values   = ["ssm.${data.aws_region.this.name}.amazonaws.com"]
    }
  }

  dynamic "statement" {
    for_each = var.bundle_bucket_arn == "" ? [] : [1]
    content {
      sid       = "ReadBundle"
      actions   = ["s3:GetObject", "s3:ListBucket"]
      resources = [var.bundle_bucket_arn, "${var.bundle_bucket_arn}/*"]
    }
  }
}

resource "aws_iam_role_policy" "this" {
  name   = var.name
  role   = var.role_name
  policy = data.aws_iam_policy_document.this.json
}

output "policy_name" {
  value = aws_iam_role_policy.this.name
}
