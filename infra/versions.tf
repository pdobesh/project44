terraform {
  required_version = "~> 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Partial configuration: bucket and region come from -backend-config in CI
  # (GitHub secret TF_STATE_BUCKET, variable AWS_REGION), from the bootstrap outputs.
  # Native S3 locking (.tflock next to the state), no DynamoDB.
  backend "s3" {
    key          = "infra/terraform.tfstate"
    use_lockfile = true
    encrypt      = true
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
      Repo      = "github.com/pdobesh/project44"
    }
  }
}
