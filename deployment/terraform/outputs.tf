output "service_url" {
  description = "Deployed Cloud Run service URL."
  value       = google_cloud_run_v2_service.app.uri
}

output "runtime_service_account_email" {
  description = "Email of the dedicated least-privilege Cloud Run service account."
  value       = google_service_account.runner.email
}

output "artifact_registry_uri" {
  description = "Artifact Registry Docker repository URI."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "firestore_database_name" {
  description = "Dedicated Firestore Native database name."
  value       = google_firestore_database.atelier.name
}

output "model_armor_template_name" {
  description = "Full resource name of the Model Armor guardrail template."
  value       = google_model_armor_template.guardrail.id
}

output "agent_engine_id" {
  description = "Vertex AI Agent Engine identifier backing ADK Sessions and Memory Bank."
  value       = local.resolved_agent_engine_id
}

output "app_password_secret_id" {
  description = "Secret Manager secret ID holding APP_PASSWORD (value intentionally omitted)."
  value       = google_secret_manager_secret.app_password.secret_id
}

output "session_signing_key_secret_id" {
  description = "Secret Manager secret ID holding SESSION_SIGNING_KEY (value intentionally omitted)."
  value       = google_secret_manager_secret.session_signing_key.secret_id
}

output "wif_provider_name" {
  description = "Optional GitHub Actions Workload Identity Pool Provider resource name."
  value       = var.enable_github_wif ? google_iam_workload_identity_pool_provider.github[0].name : null
}

output "cicd_service_account_email" {
  description = "Optional GitHub Actions deployer service account email."
  value       = var.enable_github_wif ? google_service_account.cicd_deployer[0].email : null
}
