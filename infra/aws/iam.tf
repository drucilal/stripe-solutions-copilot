# Least-privilege IAM roles for ECS Fargate execution, the agent task and the
# MCP policy gateway task. Secret access is separated so the agent task never
# holds the restricted Stripe MCP write token and the gateway never invokes Bedrock.

data "aws_iam_policy_document" "ecs_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "gateway_execution" {
  name               = "${var.project}-gateway-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "gateway_execution_managed" {
  role       = aws_iam_role.gateway_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "gateway_execution_secrets" {
  statement {
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      aws_secretsmanager_secret.database_url.arn,
      aws_secretsmanager_secret.stripe_agent_key.arn,
    ]
  }
}

resource "aws_iam_role_policy" "gateway_execution_secrets" {
  name   = "${var.project}-gateway-execution-secrets"
  role   = aws_iam_role.gateway_execution.id
  policy = data.aws_iam_policy_document.gateway_execution_secrets.json
}

resource "aws_iam_role" "agent_execution" {
  name               = "${var.project}-agent-execution"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

resource "aws_iam_role_policy_attachment" "agent_execution_managed" {
  role       = aws_iam_role.agent_execution.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

data "aws_iam_policy_document" "agent_execution_secrets" {
  statement {
    actions = ["secretsmanager:GetSecretValue"]
    resources = [
      aws_secretsmanager_secret.database_url.arn,
      aws_secretsmanager_secret.stripe_verify_key.arn,
    ]
  }
}

resource "aws_iam_role_policy" "agent_execution_secrets" {
  name   = "${var.project}-agent-execution-secrets"
  role   = aws_iam_role.agent_execution.id
  policy = data.aws_iam_policy_document.agent_execution_secrets.json
}

# Agent task role: invoke scoped Claude models on Amazon Bedrock via IAM (no static API key).
resource "aws_iam_role" "agent_task" {
  name               = "${var.project}-agent-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}

data "aws_iam_policy_document" "agent_bedrock" {
  statement {
    actions   = ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"]
    resources = var.bedrock_model_arns
  }
}

resource "aws_iam_role_policy" "agent_bedrock" {
  name   = "${var.project}-agent-bedrock"
  role   = aws_iam_role.agent_task.id
  policy = data.aws_iam_policy_document.agent_bedrock.json
}

# Gateway task role: minimal runtime permissions (credentials injected via Secrets Manager).
resource "aws_iam_role" "gateway_task" {
  name               = "${var.project}-gateway-task"
  assume_role_policy = data.aws_iam_policy_document.ecs_assume.json
}
