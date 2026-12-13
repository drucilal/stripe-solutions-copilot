terraform {
  required_version = ">= 1.6.0"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

# --- Secrets (values populated out-of-band; never stored in Terraform state) ---

resource "aws_secretsmanager_secret" "database_url" {
  name = "${var.project}/database-url"
}

resource "aws_secretsmanager_secret" "stripe_agent_key" {
  name = "${var.project}/stripe-agent-api-key"
}

resource "aws_secretsmanager_secret" "stripe_verify_key" {
  name = "${var.project}/stripe-verify-key"
}

# --- Networking & Security Groups ---

resource "aws_security_group" "tasks" {
  name        = "${var.project}-ecs-tasks"
  description = "Private egress for agent and policy-gateway ECS tasks"
  vpc_id      = var.vpc_id

  ingress {
    description = "Agent to gateway MCP over private VPC"
    from_port   = 8765
    to_port     = 8765
    protocol    = "tcp"
    self        = true
  }

  egress {
    description = "Agent to gateway MCP over private VPC"
    from_port   = 8765
    to_port     = 8765
    protocol    = "tcp"
    self        = true
  }

  egress {
    description = "HTTPS egress to Stripe MCP, Stripe API and AWS endpoints"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "rds" {
  name        = "${var.project}-rds"
  description = "PostgreSQL access restricted to ECS tasks only"
  vpc_id      = var.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.tasks.id]
  }
}

resource "aws_security_group_rule" "tasks_to_rds" {
  type                     = "egress"
  description              = "PostgreSQL egress from ECS tasks to RDS"
  from_port                = 5432
  to_port                  = 5432
  protocol                 = "tcp"
  security_group_id        = aws_security_group.tasks.id
  source_security_group_id = aws_security_group.rds.id
}

# --- RDS PostgreSQL 16 (pgvector docs index + multi-replica gateway_audit) ---

resource "aws_db_subnet_group" "postgres" {
  name       = "${var.project}-db-subnets"
  subnet_ids = var.private_subnet_ids
}

resource "aws_db_instance" "postgres" {
  identifier             = "${var.project}-pg"
  engine                 = "postgres"
  engine_version         = "16"
  instance_class         = var.db_instance_class
  allocated_storage      = 20
  storage_encrypted      = true
  publicly_accessible    = false
  db_name                = "copilot"
  username               = "copilot"
  manage_master_user_password = true
  db_subnet_group_name   = aws_db_subnet_group.postgres.name
  vpc_security_group_ids = [aws_security_group.rds.id]
  skip_final_snapshot    = true
}

# --- CloudWatch Logs & Alarms ---

resource "aws_cloudwatch_log_group" "gateway" {
  name              = "/ecs/${var.project}/policy-gateway"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_group" "agent" {
  name              = "/ecs/${var.project}/agent"
  retention_in_days = var.log_retention_days
}

resource "aws_cloudwatch_log_metric_filter" "audit_write_errors" {
  name           = "${var.project}-audit-write-errors"
  pattern        = "\"policy-gateway: audit\""
  log_group_name = aws_cloudwatch_log_group.gateway.name

  metric_transformation {
    name      = "AuditLogErrors"
    namespace = "McpPolicyGateway"
    value     = "1"
  }
}

resource "aws_cloudwatch_metric_alarm" "audit_errors_alarm" {
  alarm_name          = "${var.project}-audit-errors"
  comparison_operator = "GreaterThanThreshold"
  evaluation_periods  = 1
  metric_name         = "AuditLogErrors"
  namespace           = "McpPolicyGateway"
  period              = 300
  statistic           = "Sum"
  threshold           = 0
  alarm_description   = "Triggers if the fail-closed gateway audit store reports any write/read error."
}

# --- ECS Fargate Cluster & Multi-Replica Policy Gateway Service ---

resource "aws_ecs_cluster" "main" {
  name = "${var.project}-cluster"

  setting {
    name  = "containerInsights"
    value = "enabled"
  }
}

resource "aws_ecs_task_definition" "gateway" {
  family                   = "${var.project}-gateway"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  execution_role_arn       = aws_iam_role.gateway_execution.arn
  task_role_arn            = aws_iam_role.gateway_task.arn

  container_definitions = jsonencode([
    {
      name      = "policy-gateway"
      image     = var.gateway_image
      essential = true
      portMappings = [
        { containerPort = 8765, protocol = "tcp" }
      ]
      secrets = [
        { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url.arn },
        { name = "STRIPE_AGENT_API_KEY", valueFrom = aws_secretsmanager_secret.stripe_agent_key.arn }
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.gateway.name
          "awslogs-region"        = var.aws_region
          "awslogs-stream-prefix" = "gateway"
        }
      }
    }
  ])
}

resource "aws_ecs_service" "gateway" {
  name            = "${var.project}-gateway"
  cluster         = aws_ecs_cluster.main.id
  task_definition = aws_ecs_task_definition.gateway.arn
  desired_count   = 2 # Multi-replica safe via atomic Postgres claim_forwarded()
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = var.private_subnet_ids
    security_groups  = [aws_security_group.tasks.id]
    assign_public_ip = false
  }
}

resource "aws_ecs_task_definition" "agent" {
  family                   = "${var.project}-agent"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.agent_execution.arn
  task_role_arn            = aws_iam_role.agent_task.arn

  container_definitions = jsonencode([
    {
      name      = "agent"
      image     = var.agent_image
      essential = true
      environment = [
        { name = "AWS_REGION", value = var.aws_region }
      ]
      secrets = [
        { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url.arn },
        { name = "STRIPE_SECRET_KEY", valueFrom = aws_secretsmanager_secret.stripe_verify_key.arn }
      ]
      logConfiguration = {
        logDriver = "awslogs"
        options = {
          "awslogs-group"         = aws_cloudwatch_log_group.agent.name
          "awslogs-region"        = var.aws_region
          "awslogs-stream-prefix" = "agent"
        }
      }
    }
  ])
}
