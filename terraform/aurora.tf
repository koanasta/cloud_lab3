resource "aws_rds_cluster" "main" {
  cluster_identifier          = "${var.project}-db"
  engine                      = "aurora-postgresql"
  engine_mode                 = "provisioned"
  engine_version              = var.db_engine_version
  database_name               = "telemetry"
  master_username             = "telemetry_admin"
  manage_master_user_password = true
  enable_http_endpoint        = true
  db_subnet_group_name        = aws_db_subnet_group.main.name
  vpc_security_group_ids      = [aws_security_group.db.id]
  storage_encrypted           = true
  backup_retention_period     = 1
  skip_final_snapshot         = true
  deletion_protection         = false
  apply_immediately           = true

  serverlessv2_scaling_configuration {
    min_capacity             = 0
    max_capacity             = var.db_max_capacity
    seconds_until_auto_pause = var.db_auto_pause_seconds
  }
}

resource "aws_rds_cluster_instance" "main" {
  identifier          = "${var.project}-db-1"
  cluster_identifier  = aws_rds_cluster.main.id
  instance_class      = "db.serverless"
  engine              = aws_rds_cluster.main.engine
  engine_version      = aws_rds_cluster.main.engine_version
  publicly_accessible = false
}

locals {
  db_secret_arn = aws_rds_cluster.main.master_user_secret[0].secret_arn
}
