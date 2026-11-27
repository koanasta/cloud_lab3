data "archive_file" "functions" {
  type        = "zip"
  source_dir  = "${path.module}/../functions/app"
  output_path = "${path.module}/build/functions.zip"
  excludes    = ["__pycache__"]
}

resource "random_password" "api_key" {
  length  = 40
  special = false
}

locals {
  functions = {
    ingest    = { handler = "ingest.handler", timeout = 5, memory = 256 }
    processor = { handler = "processor.handler", timeout = 30, memory = 256 }
    history   = { handler = "history.handler", timeout = 30, memory = 256 }
    upload    = { handler = "upload.handler", timeout = 5, memory = 128 }
    migrate   = { handler = "migrate.handler", timeout = 120, memory = 128 }
  }

  function_env = {
    API_KEY        = random_password.api_key.result
    QUEUE_URL      = aws_sqs_queue.measurements.url
    DB_CLUSTER_ARN = aws_rds_cluster.main.arn
    DB_SECRET_ARN  = local.db_secret_arn
    DB_NAME        = aws_rds_cluster.main.database_name
    RAW_TABLE      = aws_dynamodb_table.raw.name
    IMAGES_BUCKET  = aws_s3_bucket.images.bucket
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "function" {
  for_each           = local.functions
  name               = "${var.project}-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  for_each   = local.functions
  role       = aws_iam_role.function[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_cloudwatch_log_group" "function" {
  for_each          = local.functions
  name              = "/aws/lambda/${var.project}-${each.key}"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "function" {
  for_each         = local.functions
  function_name    = "${var.project}-${each.key}"
  role             = aws_iam_role.function[each.key].arn
  runtime          = "python3.13"
  handler          = each.value.handler
  timeout          = each.value.timeout
  memory_size      = each.value.memory
  filename         = data.archive_file.functions.output_path
  source_code_hash = data.archive_file.functions.output_base64sha256

  environment {
    variables = local.function_env
  }

  depends_on = [
    aws_cloudwatch_log_group.function,
    aws_iam_role_policy_attachment.logs,
  ]
}

resource "aws_lambda_event_source_mapping" "processor" {
  event_source_arn                   = aws_sqs_queue.measurements.arn
  function_name                      = aws_lambda_function.function["processor"].arn
  batch_size                         = var.processor_batch_size
  maximum_batching_window_in_seconds = 1
  function_response_types            = ["ReportBatchItemFailures"]

  scaling_config {
    maximum_concurrency = var.processor_max_concurrency
  }

  depends_on = [aws_iam_role_policy.processor]
}

resource "aws_lambda_invocation" "migrate" {
  function_name = aws_lambda_function.function["migrate"].function_name
  input         = jsonencode({ schema_sha256 = filesha256("${path.module}/../functions/app/schema.sql") })

  triggers = {
    schema = filesha256("${path.module}/../functions/app/schema.sql")
  }

  depends_on = [
    aws_rds_cluster_instance.main,
    aws_iam_role_policy.database,
  ]
}
