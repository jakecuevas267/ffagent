# Deploy

Three ways to run ffagent, one image for all of them. Everything under `deploy/terraform` is plain
Terraform (validated in CI with OpenTofu); nothing is applied for you.

| Where | What it is for | Credentials | Cost (us-east, 2026) |
|---|---|---|---|
| Laptop (`docker compose`) | Reviewing proposals in the terminal | your AWS profile → SSM | nothing |
| EC2 (`deploy/terraform/ec2`) | The same, from a host that is always on; the maintainer's daily driver | instance role → SSM, no keys on the box | t4g.micro ≈ $6/month (free tier covers the first year) |
| ECS Fargate (`deploy/terraform/fargate`) | Scheduled weekly runs, a service slot for the UI, logs and state managed | task role → SSM, no keys anywhere | four 2-minute tasks a week ≈ cents; EFS and logs ≈ cents |

Nothing here changes how the agent behaves: it still proposes and never writes to a league. On a
schedule with nobody at a terminal, the runs are `--dry-run` and the report lands in CloudWatch
Logs. Approvals from a schedule need the UI or the Discord notifier (Phase B).

## Before you start

- Secrets in SSM Parameter Store under `/ffagent/`, as in [CREDENTIALS.md](CREDENTIALS.md).
- Terraform ≥ 1.6 or OpenTofu (`brew install opentofu`; `tofu` is a drop-in for `terraform` below).
- An AWS identity that can create IAM roles, S3, EC2 or ECS resources. This is the only step that
  needs broad permissions; the roles it creates can only read five parameters and one bucket.
- The image. CI publishes `ghcr.io/<owner>/ffagent:latest` (amd64 and arm64) on every green push to
  `main`. Fork the repo or point `image` at your own registry.

## 1. The config bundle

Cloud hosts have nothing to mount, so `ffagent.yaml` and your playbooks travel in a private,
versioned, encrypted bucket; the app downloads them at startup when `FFAGENT_BUNDLE` is set (only
`ffagent.yaml` and `playbook/*.md` are accepted, nothing else can be written into the app).

```bash
cd deploy/terraform/bundle && terraform init && terraform apply -var region=us-east-1
```

Re-apply after editing `ffagent.yaml` or a playbook; objects are versioned. Outputs: `bucket`, `bundle_uri`.

## 2a. EC2

```bash
cd deploy/terraform/ec2 && terraform init && terraform apply -var region=us-east-1 -var image=ghcr.io/<owner>/ffagent:latest -var bundle_bucket=<bucket output>
```

Then use the `connect` output (Session Manager: no SSH, no inbound port, no key pair):

```bash
aws ssm start-session --target <instance id> --region us-east-1
```

```bash
sudo ffagent secrets check --probe
```

```bash
sudo ffagent run lineup
```

The wrapper runs the image with the instance role (IMDSv2, hop limit 2 so the container can reach
it), the bundle, and `/opt/ffagent/data` as the persistent store. `docker pull <image>` picks up a new
release. `-var instance_type=t3a.micro -var architecture=x86_64` if you prefer x86.

## 2b. ECS Fargate

```bash
cd deploy/terraform/fargate && terraform init && terraform apply -var region=us-east-1 -var image=ghcr.io/<owner>/ffagent:latest -var bundle_bucket=<bucket output>
```

What it creates: a cluster; a task definition (0.25 vCPU, 512 MB) with the image, the bundle and
`/app/data` on an encrypted EFS access point owned by the image's user; an execution role (pull,
logs) and a task role (SSM read, bundle read, EFS mount); a log group `/ffagent` with 30-day
retention; a service `ffagent-ui` at desired count 0 for Phase B; and EventBridge Scheduler rules
that run one task per workflow, by default in `America/New_York`:

| Schedule | When | Command |
|---|---|---|
| waivers | Tuesday 09:00 | `run waivers --dry-run` |
| lineup | Thursday 09:00 | `run lineup --dry-run` |
| audit | Thursday 10:00 | `run audit --dry-run` |
| injury | Sunday 10:00 | `run injury --dry-run` |

Override `schedules` and `schedule_timezone` in a `.tfvars` to match your leagues. The `run_once`
output is a ready `aws ecs run-task` command for trying a workflow immediately; read it in the log
group. Tasks run in the default VPC's public subnets with a public IP (no NAT to pay for) and an
outbound-only security group.

## 3. Deploys from GitHub Actions, without stored keys

```bash
cd deploy/terraform/github_oidc && terraform init && terraform apply -var region=us-east-1 -var github_repository=<owner>/ffagent -var cluster_arn=<fargate output> -var 'task_role_arns=<fargate output>'
```

Set repository variables (Settings → Secrets and variables → Actions → Variables): `AWS_DEPLOY_ROLE_ARN`
(the output), `AWS_REGION`, `ECS_CLUSTER`, and `ECS_SERVICE` once the UI service runs. The `deploy`
workflow runs after a green `ci` on `main`, assumes the role with the job's OIDC token, and rolls the
service. Scheduled tasks need no deploy step: each run pulls `:latest`. Without the variables the
workflow does nothing, so forks are inert.

## 4. Retire the access key

Once a role-based host works, the laptop's IAM user key is the last long-lived credential:

```bash
aws iam list-access-keys --user-name ffagent
```

```bash
aws iam delete-access-key --user-name ffagent --access-key-id <id>
```

Keep the user (or delete it too) and run `ffagent secrets set` from the EC2 host from then on, or
give your laptop profile `AssumeRole` into a short-lived role instead.

## Tearing down

`terraform destroy` in each root, in reverse order (github_oidc, fargate or ec2, bundle). The bundle
bucket has `force_destroy` so the versioned objects go with it. EFS data is deleted with the file
system; copy `/app/data/ffagent.sqlite` out first if you want the decision history.
