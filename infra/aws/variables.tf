variable "project" {
  type        = string
  default     = "mcp-policy-agent"
  description = "Resource name prefix."
}

variable "aws_region" {
  type        = string
  default     = "us-west-2"
  description = "AWS region for ECS, RDS and Amazon Bedrock."
}

variable "vpc_id" {
  type        = string
  description = "Existing VPC id with private subnets and NAT/VPC endpoints."
}

variable "private_subnet_ids" {
  type        = list(string)
  description = "Private subnets for ECS Fargate tasks and RDS PostgreSQL."
}

variable "agent_image" {
  type        = string
  description = "ECR image URI for the agent container."
}

variable "gateway_image" {
  type        = string
  description = "ECR image URI for the MCP policy gateway container."
}

variable "bedrock_model_arns" {
  type = list(string)
  default = [
    "arn:aws:bedrock:us-west-2::foundation-model/anthropic.claude-*",
    "arn:aws:bedrock:us-west-2:*:inference-profile/us.anthropic.claude-*"
  ]
  description = "Scoped Amazon Bedrock model/inference-profile ARNs the agent task may invoke."
}

variable "db_instance_class" {
  type        = string
  default     = "db.t4g.micro"
  description = "RDS PostgreSQL instance class for pgvector and gateway_audit."
}

variable "log_retention_days" {
  type        = number
  default     = 30
  description = "CloudWatch log retention in days."
}
