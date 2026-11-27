variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "project" {
  type    = string
  default = "iot-lab3"
}

variable "db_engine_version" {
  type    = string
  default = "16.11"
}

variable "db_max_capacity" {
  type    = number
  default = 2
}

variable "db_auto_pause_seconds" {
  type    = number
  default = 300
}

variable "processor_batch_size" {
  type    = number
  default = 100
}

variable "processor_max_concurrency" {
  type    = number
  default = 2
}

variable "max_receive_count" {
  type    = number
  default = 3
}

variable "api_rate_limit" {
  type    = number
  default = 300
}

variable "log_retention_days" {
  type    = number
  default = 3
}
