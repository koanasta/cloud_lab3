data "aws_iam_policy_document" "database" {
  statement {
    actions   = ["rds-data:ExecuteStatement", "rds-data:BatchExecuteStatement"]
    resources = [aws_rds_cluster.main.arn]
  }

  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [local.db_secret_arn]
  }
}

resource "aws_iam_role_policy" "database" {
  for_each = toset(["processor", "history", "migrate"])
  name     = "database"
  role     = aws_iam_role.function[each.key].id
  policy   = data.aws_iam_policy_document.database.json
}

data "aws_iam_policy_document" "ingest" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.measurements.arn]
  }
}

resource "aws_iam_role_policy" "ingest" {
  name   = "send-to-queue"
  role   = aws_iam_role.function["ingest"].id
  policy = data.aws_iam_policy_document.ingest.json
}

data "aws_iam_policy_document" "processor" {
  statement {
    actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
    resources = [aws_sqs_queue.measurements.arn]
  }

  statement {
    actions   = ["dynamodb:PutItem", "dynamodb:BatchWriteItem"]
    resources = [aws_dynamodb_table.raw.arn]
  }

  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.images.arn}/cameras/*"]
  }
}

resource "aws_iam_role_policy" "processor" {
  name   = "process-queue"
  role   = aws_iam_role.function["processor"].id
  policy = data.aws_iam_policy_document.processor.json
}

data "aws_iam_policy_document" "history" {
  statement {
    actions   = ["dynamodb:Query"]
    resources = [aws_dynamodb_table.raw.arn]
  }

  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.images.arn}/cameras/*"]
  }
}

resource "aws_iam_role_policy" "history" {
  name   = "read-history"
  role   = aws_iam_role.function["history"].id
  policy = data.aws_iam_policy_document.history.json
}

data "aws_iam_policy_document" "upload" {
  statement {
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.images.arn}/cameras/*"]
  }
}

resource "aws_iam_role_policy" "upload" {
  name   = "sign-uploads"
  role   = aws_iam_role.function["upload"].id
  policy = data.aws_iam_policy_document.upload.json
}
