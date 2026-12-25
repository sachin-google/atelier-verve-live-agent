# Optional keyless GitHub Actions CI/CD authentication via Workload Identity
# Federation (WIF). Enabled only when var.enable_github_wif = true.
# Restricted strictly to push and workflow_dispatch events on refs/heads/main.

locals {
  cicd_roles = toset([
    "roles/aiplatform.user",
    "roles/artifactregistry.writer",
    "roles/cloudbuild.builds.editor",
    "roles/datastore.user",
    "roles/logging.viewer",
    "roles/run.developer",
    "roles/storage.objectAdmin",
  ])
}

resource "google_service_account" "cicd_deployer" {
  count        = var.enable_github_wif ? 1 : 0
  project      = var.project_id
  account_id   = "atelier-verve-cicd"
  display_name = "Atelier Verve GitHub Actions Deployer"
  description  = "Keyless CI/CD identity for live ADK evals and Cloud Run deploys."
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "cicd_roles" {
  for_each = var.enable_github_wif ? local.cicd_roles : toset([])
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.cicd_deployer[0].email}"
}

resource "google_service_account_iam_member" "cicd_act_as_runner" {
  count              = var.enable_github_wif ? 1 : 0
  service_account_id = google_service_account.runner.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.cicd_deployer[0].email}"
}

resource "google_iam_workload_identity_pool" "github" {
  count                     = var.enable_github_wif ? 1 : 0
  project                   = var.project_id
  workload_identity_pool_id = "atelier-verve-github-pool"
  display_name              = "Atelier Verve GitHub Pool"
  description               = "OIDC pool for Atelier Verve GitHub Actions workflows."
  depends_on                = [google_project_service.apis]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  count                              = var.enable_github_wif ? 1 : 0
  project                            = var.project_id
  workload_identity_pool_id          = google_iam_workload_identity_pool.github[0].workload_identity_pool_id
  workload_identity_pool_provider_id = "atelier-verve-github-oidc"
  display_name                       = "GitHub Actions OIDC"

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }

  attribute_mapping = {
    "google.subject"             = "assertion.sub"
    "attribute.repository"       = "assertion.repository"
    "attribute.repository_owner" = "assertion.repository_owner"
    "attribute.ref"              = "assertion.ref"
    "attribute.event_name"       = "assertion.event_name"
  }

  attribute_condition = join(" && ", [
    "attribute.repository == '${var.github_repository_owner}/${var.github_repository_name}'",
    "attribute.ref == 'refs/heads/main'",
    "(attribute.event_name == 'push' || attribute.event_name == 'workflow_dispatch')",
  ])

  lifecycle {
    precondition {
      condition     = var.github_repository_owner != "" && var.github_repository_name != ""
      error_message = "github_repository_owner and github_repository_name must be set when enable_github_wif = true."
    }
  }
}

resource "google_service_account_iam_member" "github_wif_user" {
  count              = var.enable_github_wif ? 1 : 0
  service_account_id = google_service_account.cicd_deployer[0].name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/projects/${data.google_project.current.number}/locations/global/workloadIdentityPools/${google_iam_workload_identity_pool.github[0].workload_identity_pool_id}/attribute.repository/${var.github_repository_owner}/${var.github_repository_name}"
}
