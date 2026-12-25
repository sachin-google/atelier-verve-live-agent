terraform {
  required_version = ">= 1.10.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 7.28"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }

  # Local state is used by default and strictly gitignored (*.tfstate*).
  # For shared team/CI deployments, switch to a remote GCS backend:
  #
  # backend "gcs" {
  #   bucket = "your-terraform-state-bucket"
  #   prefix = "atelier-verve-live-agent"
  # }
}

provider "google" {
  project = var.project_id
  region  = var.region
}
