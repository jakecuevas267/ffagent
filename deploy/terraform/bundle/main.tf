# The config bundle: a private bucket holding your ffagent.yaml and playbooks, read by the EC2 or
# Fargate host at startup (FFAGENT_BUNDLE). Apply this root first; the others take its outputs.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.40"
    }
  }
}

provider "aws" {
  region = var.region
}

variable "region" {
  type        = string
  description = "AWS region (the same one your SSM parameters live in)"
}

variable "name" {
  type    = string
  default = "ffagent"
}

variable "config_file" {
  type        = string
  default     = "../../../ffagent.yaml"
  description = "Path to your ffagent.yaml (never committed; the bucket is private)"
}

variable "playbook_dir" {
  type        = string
  default     = "../../../playbook"
  description = "Directory of playbook/*.md; your personal files included"
}

resource "aws_s3_bucket" "this" {
  bucket_prefix = "${var.name}-bundle-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "this" {
  bucket                  = aws_s3_bucket.this.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  bucket = aws_s3_bucket.this.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_versioning" "this" {
  bucket = aws_s3_bucket.this.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_object" "config" {
  bucket = aws_s3_bucket.this.id
  key    = "${var.name}/ffagent.yaml"
  source = var.config_file
  etag   = filemd5(var.config_file)
}

resource "aws_s3_object" "playbook" {
  for_each = fileset(var.playbook_dir, "*.md")
  bucket   = aws_s3_bucket.this.id
  key      = "${var.name}/playbook/${each.value}"
  source   = "${var.playbook_dir}/${each.value}"
  etag     = filemd5("${var.playbook_dir}/${each.value}")
}

output "bucket" {
  value = aws_s3_bucket.this.bucket
}

output "bucket_arn" {
  value = aws_s3_bucket.this.arn
}

output "bundle_uri" {
  value       = "s3://${aws_s3_bucket.this.bucket}/${var.name}"
  description = "Value for FFAGENT_BUNDLE"
}
