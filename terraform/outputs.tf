output "api_url" {
  value = aws_apigatewayv2_stage.default.invoke_url
}

output "api_key" {
  value     = random_password.api_key.result
  sensitive = true
}

output "queue_url" {
  value = aws_sqs_queue.measurements.url
}

output "dlq_url" {
  value = aws_sqs_queue.dlq.url
}

output "db_cluster_arn" {
  value = aws_rds_cluster.main.arn
}

output "db_secret_arn" {
  value = local.db_secret_arn
}

output "raw_table" {
  value = aws_dynamodb_table.raw.name
}

output "images_bucket" {
  value = aws_s3_bucket.images.bucket
}

output "migration_result" {
  value = jsondecode(aws_lambda_invocation.migrate.result)
}

output "log_groups" {
  value = { for name, group in aws_cloudwatch_log_group.function : name => group.name }
}
