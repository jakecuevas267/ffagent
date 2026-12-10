# EC2 target: one small instance with an instance role (no keys on the box), Docker, and an `ffagent`
# wrapper that runs the published image with the bundle and SSM. Reach it with Session Manager; there
# is no SSH port and no inbound rule. For a maintainer's own daily use.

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

data "aws_vpc" "default" {
  default = true
}

data "aws_subnets" "default" {
  filter {
    name   = "vpc-id"
    values = [data.aws_vpc.default.id]
  }
}

data "aws_ssm_parameter" "ami" {
  name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-${var.architecture}"
}

data "aws_s3_bucket" "bundle" {
  bucket = var.bundle_bucket
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "instance" {
  name               = "${var.name}-ec2"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "session_manager" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

module "access" {
  source            = "../modules/ffagent_access"
  name              = "${var.name}-access"
  role_name         = aws_iam_role.instance.name
  ssm_prefix        = var.ssm_prefix
  bundle_bucket_arn = data.aws_s3_bucket.bundle.arn
}

resource "aws_iam_instance_profile" "this" {
  name = "${var.name}-ec2"
  role = aws_iam_role.instance.name
}

resource "aws_security_group" "this" {
  name        = "${var.name}-ec2"
  description = "ffagent host: outbound only; access through Session Manager"
  vpc_id      = data.aws_vpc.default.id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "this" {
  ami                    = data.aws_ssm_parameter.ami.value
  instance_type          = var.instance_type
  subnet_id              = data.aws_subnets.default.ids[0]
  vpc_security_group_ids = [aws_security_group.this.id]
  iam_instance_profile   = aws_iam_instance_profile.this.name

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2 # containers reach the instance role through IMDSv2
  }

  root_block_device {
    volume_size = var.volume_gb
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    image      = var.image
    region     = var.region
    bundle_uri = "s3://${var.bundle_bucket}/${var.bundle_prefix}"
  })
  user_data_replace_on_change = true

  tags = {
    Name = var.name
  }
}
