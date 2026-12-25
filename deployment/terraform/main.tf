# Atelier Verve Live Agent — Google Cloud Infrastructure as Code
#
# Provisions:
#   - Required GCP APIs (disable_on_destroy = false)
#   - Dedicated least-privilege runtime service account
#   - Artifact Registry Docker repository
#   - Secret Manager secrets with auto-generated initial versions (no hardcoded values)
#   - Dedicated Firestore Native database + 768-d flat vector index on catalog.embedding
#   - Google Cloud Model Armor guardrail template (PI/jailbreak + RAI)
#   - Vertex AI Agent Engine (Reasoning Engine) for ADK Sessions & Memory Bank
#   - Cloud Run v2 service configured for streaming WebSockets, OTel, and Secret Manager

locals {
  required_apis = toset([
    "aiplatform.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "dlp.googleapis.com",
    "firestore.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "logging.googleapis.com",
    "modelarmor.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
    "telemetry.googleapis.com",
  ])

  runtime_roles = toset([
    "roles/aiplatform.user",
    "roles/datastore.user",
    "roles/dlp.user",
    "roles/modelarmor.user",
    "roles/cloudtrace.agent",
    "roles/logging.logWriter",
    "roles/telemetry.tracesWriter",
  ])

  resolved_agent_engine_id = (
    var.agent_engine_id != ""
    ? var.agent_engine_id
    : (var.create_agent_engine ? google_vertex_ai_reasoning_engine.sessions_and_memory[0].name : "")
  )

  default_service_url = "https://${var.service_name}-${data.google_project.current.number}.${var.region}.run.app"
  resolved_origins    = var.allowed_origins != "" ? var.allowed_origins : local.default_service_url

  runtime_env = {
    GOOGLE_CLOUD_PROJECT                               = var.project_id
    GOOGLE_CLOUD_LOCATION                              = var.model_location
    GOOGLE_GENAI_USE_ENTERPRISE                        = "true"
    GCP_REGION                                         = var.region
    LIVE_MODEL_LOCATION                                = var.live_model_location
    EMBEDDING_LOCATION                                 = var.region
    LIVE_MODEL_ID                                      = var.live_model_id
    FAST_MODEL_ID                                      = var.fast_model_id
    PLANNING_MODEL_ID                                  = var.planning_model_id
    LIGHTWEIGHT_MODEL_ID                               = var.lightweight_model_id
    EMBEDDING_MODEL_ID                                 = var.embedding_model_id
    EMBEDDING_DIMENSION                                = tostring(var.embedding_dimension)
    LIVE_API_VERSION                                   = "v1"
    AUTH_REQUIRED                                      = "true"
    STORAGE_BACKEND                                    = "firestore"
    FIRESTORE_DATABASE                                 = google_firestore_database.atelier.name
    SESSION_BACKEND                                    = "agent_engine"
    MEMORY_BACKEND                                     = "memory_bank"
    AGENT_ENGINE_ID                                    = local.resolved_agent_engine_id
    AGENT_ENGINE_LOCATION                              = var.region
    AGENT_ENGINE_DISPLAY_NAME                          = var.service_name
    EMBEDDING_MODE                                     = "vertex"
    MEMORY_WORKER_ENABLED                              = "true"
    MODEL_ARMOR_TEMPLATE_NAME                          = google_model_armor_template.guardrail.id
    MODEL_ARMOR_BLOCK_ON_FAILURE                       = tostring(var.model_armor_block_on_failure)
    DLP_ENABLED                                        = tostring(var.dlp_enabled)
    MAX_DISCOUNT_PERCENT                               = tostring(var.max_discount_percent)
    HITL_DISCOUNT_THRESHOLD_PERCENT                    = tostring(var.hitl_discount_threshold_percent)
    LOG_LEVEL                                          = "INFO"
    TRACE_EXPORTER                                     = "cloud_trace"
    OTEL_SERVICE_NAME                                  = var.service_name
    OTEL_TRACES_SAMPLER                                = "always_on"
    ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS               = "false"
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT = "NO_CONTENT"
    ENABLE_CUSTOM_MEDIA_UPLOAD                         = tostring(var.enable_custom_media_upload)
    ALLOWED_ORIGINS                                    = local.resolved_origins
  }
}

# ---------------------------------------------------------------------------
# APIs & Project Metadata
# ---------------------------------------------------------------------------

resource "google_project_service" "apis" {
  for_each           = local.required_apis
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

data "google_project" "current" {
  project_id = var.project_id
  depends_on = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Dedicated Least-Privilege Runtime Service Account
# ---------------------------------------------------------------------------

resource "google_service_account" "runner" {
  project      = var.project_id
  account_id   = "atelier-verve-runner"
  display_name = "Atelier Verve Live Agent Runtime"
  description  = "Least-privilege identity for the Atelier Verve Cloud Run service."
  depends_on   = [google_project_service.apis]
}

resource "google_project_iam_member" "runner_roles" {
  for_each = local.runtime_roles
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.runner.email}"
}

# ---------------------------------------------------------------------------
# Artifact Registry
# ---------------------------------------------------------------------------

resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = var.artifact_registry_repo
  description   = "Container images for Atelier Verve Live Agent."
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Secret Manager (auto-generated random values; never hardcoded in VCS)
# Note: Terraform state holds generated values, so keep *.tfstate strictly
# gitignored or stored in an encrypted, access-controlled GCS backend.
# ---------------------------------------------------------------------------

resource "random_password" "app_password" {
  length           = 32
  special          = true
  override_special = "-_"
}

resource "random_password" "session_signing_key" {
  length           = 48
  special          = true
  override_special = "-_"
}

resource "google_secret_manager_secret" "app_password" {
  project   = var.project_id
  secret_id = "atelier-verve-app-password"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "app_password_initial" {
  secret      = google_secret_manager_secret.app_password.id
  secret_data = random_password.app_password.result

  lifecycle {
    ignore_changes = [secret_data]
  }
}

resource "google_secret_manager_secret" "session_signing_key" {
  project   = var.project_id
  secret_id = "atelier-verve-session-signing-key"

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "session_signing_key_initial" {
  secret      = google_secret_manager_secret.session_signing_key.id
  secret_data = random_password.session_signing_key.result

  lifecycle {
    ignore_changes = [secret_data]
  }
}

# Secret-scoped IAM bindings (never project-wide secretAccessor).
resource "google_secret_manager_secret_iam_member" "runner_app_password" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.app_password.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runner.email}"
}

resource "google_secret_manager_secret_iam_member" "runner_session_signing_key" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.session_signing_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runner.email}"
}

# ---------------------------------------------------------------------------
# Dedicated Firestore Native Database & 768-d Catalog Vector Index
# ---------------------------------------------------------------------------

resource "google_firestore_database" "atelier" {
  project         = var.project_id
  name            = var.firestore_database
  location_id     = var.region
  type            = "FIRESTORE_NATIVE"
  deletion_policy = "DELETE"
  depends_on      = [google_project_service.apis]
}

resource "google_firestore_index" "catalog_embedding" {
  project     = var.project_id
  database    = google_firestore_database.atelier.name
  collection  = "catalog"
  query_scope = "COLLECTION"

  fields {
    field_path = "__name__"
    order      = "ASCENDING"
  }

  fields {
    field_path = "embedding"
    vector_config {
      dimension = var.embedding_dimension
      flat {}
    }
  }
}

# ---------------------------------------------------------------------------
# Google Cloud Model Armor Guardrail Template
# ---------------------------------------------------------------------------

resource "google_model_armor_template" "guardrail" {
  project     = var.project_id
  location    = var.region
  template_id = var.model_armor_template_id

  labels = {
    app = "atelier-verve"
  }

  filter_config {
    pi_and_jailbreak_filter_settings {
      filter_enforcement = "ENABLED"
      confidence_level   = "MEDIUM_AND_ABOVE"
    }

    rai_settings {
      rai_filters {
        filter_type      = "HATE_SPEECH"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "HARASSMENT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "SEXUALLY_EXPLICIT"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
      rai_filters {
        filter_type      = "DANGEROUS"
        confidence_level = "MEDIUM_AND_ABOVE"
      }
    }
  }

  template_metadata {
    ignore_partial_invocation_failures = false
  }

  depends_on = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Vertex AI Agent Engine (Reasoning Engine) for ADK Sessions & Memory Bank
# ---------------------------------------------------------------------------

resource "google_vertex_ai_reasoning_engine" "sessions_and_memory" {
  count        = var.agent_engine_id == "" && var.create_agent_engine ? 1 : 0
  project      = var.project_id
  region       = var.region
  display_name = var.service_name
  description  = "Managed session and Memory Bank runtime backing Atelier Verve Live Agent."
  depends_on   = [google_project_service.apis]
}

# ---------------------------------------------------------------------------
# Cloud Run v2 Service
# ---------------------------------------------------------------------------

resource "google_cloud_run_v2_service" "app" {
  project              = var.project_id
  name                 = var.service_name
  location             = var.region
  ingress              = "INGRESS_TRAFFIC_ALL"
  invoker_iam_disabled = var.invoker_iam_disabled
  deletion_protection  = false

  labels = {
    app        = "atelier-verve"
    managed-by = "terraform"
    framework  = "google-adk"
  }

  template {
    service_account                  = google_service_account.runner.email
    timeout                          = "3600s"
    session_affinity                 = true
    max_instance_request_concurrency = var.max_instance_request_concurrency

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    containers {
      image = var.container_image

      ports {
        container_port = 8080
      }

      resources {
        limits = {
          cpu    = "2"
          memory = "2Gi"
        }
        cpu_idle          = false
        startup_cpu_boost = true
      }

      dynamic "env" {
        for_each = local.runtime_env
        content {
          name  = env.key
          value = env.value
        }
      }

      env {
        name = "APP_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.app_password.secret_id
            version = "latest"
          }
        }
      }

      env {
        name = "SESSION_SIGNING_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_signing_key.secret_id
            version = "latest"
          }
        }
      }

      startup_probe {
        http_get {
          path = "/health"
          port = 8080
        }
        initial_delay_seconds = 3
        period_seconds        = 5
        timeout_seconds       = 3
        failure_threshold     = 24
      }
    }
  }

  traffic {
    type    = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    percent = 100
  }

  lifecycle {
    ignore_changes = [
      template[0].containers[0].image,
    ]
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.runner_roles,
    google_secret_manager_secret_version.app_password_initial,
    google_secret_manager_secret_version.session_signing_key_initial,
    google_secret_manager_secret_iam_member.runner_app_password,
    google_secret_manager_secret_iam_member.runner_session_signing_key,
    google_firestore_index.catalog_embedding,
    google_model_armor_template.guardrail,
  ]
}
