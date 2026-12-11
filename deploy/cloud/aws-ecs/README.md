# OpsMender on AWS ECS Fargate

Reference Terraform recipe for deploying OpsMender as a Fargate service behind an Application Load Balancer. **Sprint 41 step 1**: the first of four cloud-specific recipes (ECS, Azure Container Apps, GCP Cloud Run, OCI Container Instances) layering on top of the canonical Docker image at `ghcr.io/spicydaemon/opsmender-ai`.

Per locked decision **D-023**, the OpsMender framework ships zero platform-specific knowledge. This recipe is operator-facing. It sets up the *surrounding* AWS infrastructure (cluster, task def, ALB, IAM roles, log group) that runs the standard image. Adapt and re-use as a starting point; don't expect to `terraform apply` it as-is for every environment.

## What this recipe creates

| Resource | Purpose |
|---|---|
| `aws_ecs_cluster` (Fargate) | Runs the OpsMender container. |
| `aws_ecs_task_definition` | Container spec (image, CPU/memory, env vars, secret references, health check, log driver). |
| `aws_ecs_service` | Keeps `desired_count` tasks running, attached to the target group. |
| `aws_lb` (Application LB) | Internet-facing (or internal) entry point on `:80` (or `:443` when TLS is configured). |
| `aws_lb_target_group` | Readiness-checks `/health/ready` against each Fargate task on `:8000`. |
| `aws_lb_listener` × 1-2 | Plain `:80` listener, plus an HTTPS `:443` listener when `acm_certificate_arn` is set. HTTP → HTTPS redirect lands automatically when TLS is configured. |
| `aws_security_group` × 2 | One for the ALB (internet ingress on 80/443), one for the tasks (ALB-only ingress on 8000). |
| `aws_iam_role.execution` | Pulled by Fargate to fetch the image, write logs, and read every referenced secret. |
| `aws_iam_role.task` | Empty by default. Attach a policy here if your MCP servers need AWS API access from inside the container. |
| `aws_cloudwatch_log_group` | Container stdout/stderr with `log_retention_days` retention. |

**Not created by this recipe:** VPC, subnets, NAT gateway, Route 53 records, ACM certificates, RDS Postgres, secrets in Secrets Manager. All of those are inputs you supply.

## Prerequisites

- **Terraform** 1.6 or newer.
- **AWS CLI** authenticated against the target account (used by Terraform's AWS provider).
- An existing **VPC** with at least two private subnets (with NAT egress) and two public subnets in different AZs.
- A reachable **Postgres 16+** instance (RDS, Aurora, or self-managed). Its async SQLAlchemy URL (`postgresql+asyncpg://user:pass@host:5432/opsmender`) goes into a Secrets Manager secret.
- One pre-created Secrets Manager secret holding `OPSMENDER_JWT_SECRET`. Generate with `openssl rand -hex 32` and create it via the CLI or console.
- One Secrets Manager secret per LLM provider you intend to use (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or `AZURE_OPENAI_API_KEY`). At least one is required.
- *(Optional)* An **ACM certificate** in the same region for the dashboard hostname. Without one, the ALB serves HTTP only: fine for testing, **never for production**.

## Quick start

```bash
cd deploy/cloud/aws-ecs

# 1. Copy the example tfvars file and fill it in.
cp terraform.tfvars.example terraform.tfvars
$EDITOR terraform.tfvars

# 2. Initialize Terraform and review the plan.
terraform init
terraform plan -out=opsmender.tfplan

# 3. Apply.
terraform apply opsmender.tfplan

# 4. Wait for the service to stabilize (~2 min: first task pulls the image,
#    runs Alembic migrations, then passes the /health/ready target-group check).
aws ecs wait services-stable \
  --cluster $(terraform output -raw cluster_name) \
  --services $(terraform output -raw service_name)

# 5. Hit the dashboard. The ALB DNS name comes out of Terraform.
ALB=$(terraform output -raw alb_dns_name)
curl -sS http://$ALB/health/ready
# -> {"status":"ready","database":"ok","migrations":"current"}

open http://$ALB
# Click Register; the first user becomes admin.
```

## Verification recipe

After `terraform apply` completes:

```bash
# Confirm the ECS service has the right number of tasks running.
aws ecs describe-services \
  --cluster $(terraform output -raw cluster_name) \
  --services $(terraform output -raw service_name) \
  --query 'services[0].{desired:desiredCount,running:runningCount,pending:pendingCount}'

# Tail the live log stream while you exercise the dashboard.
aws logs tail $(terraform output -raw log_group_name) --follow

# Confirm the ALB target group has healthy targets.
TG_ARN=$(aws elbv2 describe-target-groups \
  --names opsmender-tg \
  --query 'TargetGroups[0].TargetGroupArn' \
  --output text)
aws elbv2 describe-target-health --target-group-arn $TG_ARN
```

## Common cutover patterns

### Pointing a custom hostname at the ALB

```bash
# Route 53 ALIAS record (preferred: no extra hop, no TTL cost).
aws route53 change-resource-record-sets --hosted-zone-id $ZONE \
  --change-batch '{
    "Changes": [{
      "Action": "UPSERT",
      "ResourceRecordSet": {
        "Name": "opsmender.example.com",
        "Type": "A",
        "AliasTarget": {
          "DNSName": "'$(terraform output -raw alb_dns_name)'",
          "HostedZoneId": "'$(terraform output -raw alb_zone_id)'",
          "EvaluateTargetHealth": true
        }
      }
    }]
  }'
```

Once DNS resolves, set `OPSMENDER_PUBLIC_URL=https://opsmender.example.com` in `extra_environment` (so deep-link buttons in Slack cards point at the right host) and re-apply.

### Rolling a new image tag

```bash
# Update var.container_image in terraform.tfvars, then:
terraform apply -auto-approve

# Or, for an out-of-band redeploy that re-uses the same task def family:
aws ecs update-service \
  --cluster $(terraform output -raw cluster_name) \
  --service $(terraform output -raw service_name) \
  --force-new-deployment
```

### A release that changes how stored values are read

The service replaces its tasks with a rolling deployment
(`deployment_minimum_healthy_percent = 50` and
`deployment_maximum_percent = 200` in `main.tf`): new tasks start before
the old ones have all stopped, so both releases run side by side for a
while. A release whose CHANGELOG says to stop every process of the earlier
release first does not support that window (see
[Upgrading](../../../README.md#upgrading) for what goes wrong meanwhile),
and the note at the top of `main.tf` about zero-downtime upgrades does not
apply to it. For such a release, note the running tasks, scale the
service to zero, wait for those tasks to stop, then roll the image:

```bash
C=$(terraform output -raw cluster_name)
S=$(terraform output -raw service_name)
TASKS=$(aws ecs list-tasks --cluster "$C" --service-name "$S" \
  --query 'taskArns' --output text)
aws ecs update-service --cluster "$C" --service "$S" --desired-count 0
if [ -n "$TASKS" ]; then
  aws ecs wait tasks-stopped --cluster "$C" --tasks $TASKS
fi

# Update var.container_image in terraform.tfvars, then:
terraform apply
```

- Wait for the tasks themselves, not for `aws ecs wait services-stable`:
  that waiter counts running tasks, and a task leaving the load balancer
  still runs its container while it drains, so it can return while the
  earlier release still runs. `tasks-stopped` polls every 6 seconds and
  gives up after 100 checks (exit code 255); run it again until it
  returns 0. It takes up to 100 tasks; with more, wait in batches of 100
  (the recipe runs one task by default). With no task running there is
  nothing to wait for, hence the `if`.
- `terraform apply` sets the desired count back to `var.desired_count`
  with the new task definition. Requests fail until the new task is
  healthy.
- With the out-of-band redeploy above instead of `terraform apply`, give
  the count back yourself:
  `aws ecs update-service --cluster "$C" --service "$S" --desired-count 1 --force-new-deployment`
  (or your `desired_count`). It runs the new release only if the image tag
  is mutable and now points at it.
- If the apply fails before it updates the service, this brings the
  earlier release back (or give your `desired_count`):
  `aws ecs update-service --cluster "$C" --service "$S" --desired-count 1`
- If you skip the migrations at task start, as the note in `main.tf`
  suggests, run `alembic upgrade head` with the new image before the new
  task starts, for example as a one-off `aws ecs run-task` of the new
  task definition with a container command override of
  `python -m alembic upgrade head` (untried).
- These steps follow the AWS CLI reference and have not been tried with
  this recipe.

### Scaling out

```hcl
# In terraform.tfvars:
desired_count    = 4
container_cpu    = 2048
container_memory = 4096
```

For autoscaling, layer `aws_appautoscaling_target` + `aws_appautoscaling_policy` resources on top of `aws_ecs_service.this`: kept out of this baseline recipe so the surface stays small.

## Tear-down

```bash
terraform destroy
```

Terraform removes the cluster, service, ALB, target group, log group, IAM roles, and security groups. **It does not delete** your VPC, subnets, Secrets Manager secrets, or RDS instance. Those were inputs, not module-managed resources.

## Architecture summary

```
        ┌─────────────────────────────────────────────────────────┐
        │  AWS account                                            │
        │                                                         │
        │   Internet                                              │
        │      │                                                  │
        │      ▼                                                  │
        │  ┌────────────────────┐                                 │
        │  │  ALB (public SGs)  │  :80 (and :443 when TLS set)    │
        │  └─────────┬──────────┘                                 │
        │            │ readiness /health/ready                    │
        │            ▼                                            │
        │  ┌────────────────────────────────────────────┐         │
        │  │  Fargate tasks (private subnets, NAT egress) │       │
        │  │  Container :8000 - backend.api.app:create_app │      │
        │  │  Reads secrets via execution role at start    │      │
        │  └────┬─────────────┬───────────────┬────────────┘      │
        │       │             │               │                   │
        │       ▼             ▼               ▼                   │
        │  Secrets Mgr    CloudWatch      Postgres                │
        │  (3+ secrets)   (1 log group)   (BYO - RDS, Aurora,…)   │
        │                                                         │
        └─────────────────────────────────────────────────────────┘
```

## Related

- [Helm chart](../../helm/opsmender/): Kubernetes deploy.
- [Docker compose](../../../docker/docker-compose.yml): single-host deploy with bundled Postgres.
- [TASKS.md: Sprint 41](../../../docs/TASKS.md): the broader cloud-recipes plan; Azure Container Apps, Cloud Run, and OCI Container Instances are tracked as follow-on sub-sprints.
