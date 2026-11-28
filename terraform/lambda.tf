data "archive_file" "functions" {
  type        = "zip"
  source_dir  = "${path.module}/../functions/app"
  output_path = "${path.module}/build/functions.zip"
  excludes    = ["__pycache__"]
}

resource "terraform_data" "dependencies" {
  triggers_replace = filesha256("${path.module}/../functions/requirements.txt")

  provisioner "local-exec" {
    command = "python -m pip install --upgrade --no-compile --target \"${path.module}/build/layer/python\" -r \"${path.module}/../functions/requirements.txt\""
  }
}

data "archive_file" "dependencies" {
  type        = "zip"
  source_dir  = "${path.module}/build/layer"
  output_path = "${path.module}/build/layer.zip"
  depends_on  = [terraform_data.dependencies]
}

resource "aws_lambda_layer_version" "dependencies" {
  layer_name          = "${var.project}-dependencies"
  filename            = data.archive_file.dependencies.output_path
  source_code_hash    = data.archive_file.dependencies.output_base64sha256
  compatible_runtimes = ["python3.13"]
}

resource "random_password" "api_key" {
  length  = 40
  special = false
}

locals {
  functions = {
    ingest    = { handler = "ingest.handler", timeout = 5, memory = 256, database = false }
    processor = { handler = "processor.handler", timeout = 30, memory = 256, database = true }
    history   = { handler = "history.handler", timeout = 30, memory = 256, database = true }
    upload    = { handler = "upload.handler", timeout = 5, memory = 128, database = false }
    migrate   = { handler = "migrate.handler", timeout = 300, memory = 128, database = true }
  }

  function_env = {
    API_KEY       = random_password.api_key.result
    QUEUE_URL     = aws_sqs_queue.measurements.url
    DB_HOST       = aws_db_proxy.main.endpoint
    DB_PORT       = "5432"
    DB_USER       = aws_db_instance.main.username
    DB_NAME       = aws_db_instance.main.db_name
    RAW_TABLE     = aws_dynamodb_table.raw.name
    IMAGES_BUCKET = aws_s3_bucket.images.bucket
  }

  database_functions = toset([for name, function in local.functions : name if function.database])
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

resource "aws_iam_role_policy_attachment" "vpc" {
  for_each   = local.database_functions
  role       = aws_iam_role.function[each.key].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaVPCAccessExecutionRole"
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
  layers           = each.value.database ? [aws_lambda_layer_version.dependencies.arn] : []

  dynamic "vpc_config" {
    for_each = each.value.database ? [1] : []

    content {
      subnet_ids         = aws_subnet.db[*].id
      security_group_ids = [aws_security_group.lambda.id]
    }
  }

  environment {
    variables = local.function_env
  }

  depends_on = [
    aws_cloudwatch_log_group.function,
    aws_iam_role_policy_attachment.logs,
    aws_iam_role_policy_attachment.vpc,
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
    aws_db_proxy_target.main,
    aws_iam_role_policy.database,
    aws_vpc_security_group_ingress_rule.proxy_from_lambda,
    aws_vpc_security_group_egress_rule.proxy_to_db,
    aws_vpc_security_group_ingress_rule.db_from_proxy,
  ]
}
