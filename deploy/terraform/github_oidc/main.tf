# GitHub Actions deploys through a role it assumes with its OIDC token: no cloud keys stored in
# GitHub, no IAM user. Trust is limited to one repository and one branch.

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
  type = string
}

variable "name" {
  type    = string
  default = "ffagent-github-deploy"
}

variable "github_repository" {
  type        = string
  description = "owner/repo that may assume the role"
}

variable "branch" {
  type    = string
  default = "main"
}

variable "cluster_arn" {
  type        = string
  description = "Fargate root output: the only cluster the role may touch"
}

variable "task_role_arns" {
  type        = list(string)
  default     = []
  description = "Fargate root output: roles the deploy may pass when it runs a task"
}

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
  # AWS validates GitHub's certificate chain itself; the list must still be present.
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1", "1c58a3a8518e8759bf075b76b750d4f2df264fcd"]
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_repository}:ref:refs/heads/${var.branch}"]
    }
  }
}

resource "aws_iam_role" "deploy" {
  name               = var.name
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "deploy" {
  statement {
    sid       = "ReadCluster"
    actions   = ["ecs:DescribeClusters", "ecs:DescribeServices", "ecs:DescribeTaskDefinition", "ecs:DescribeTasks", "ecs:ListTasks"]
    resources = ["*"]
  }
  statement {
    sid       = "DeployInThisClusterOnly"
    actions   = ["ecs:UpdateService", "ecs:RunTask"]
    resources = ["*"]
    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = [var.cluster_arn]
    }
  }
  dynamic "statement" {
    for_each = length(var.task_role_arns) == 0 ? [] : [1]
    content {
      sid       = "PassTaskRoles"
      actions   = ["iam:PassRole"]
      resources = var.task_role_arns
    }
  }
}

resource "aws_iam_role_policy" "deploy" {
  name   = var.name
  role   = aws_iam_role.deploy.name
  policy = data.aws_iam_policy_document.deploy.json
}

output "role_arn" {
  value       = aws_iam_role.deploy.arn
  description = "Set as the AWS_DEPLOY_ROLE_ARN repository variable in GitHub"
}
