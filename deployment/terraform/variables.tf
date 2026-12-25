variable "project_id" {
  description = "Google Cloud project ID where Atelier Verve resources are provisioned."
  type        = string
}

variable "region" {
  description = "Primary Google Cloud region for Cloud Run, Firestore, Model Armor, Agent Engine, and Gemini Live."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name and resource naming prefix."
  type        = string
  default     = "atelier-verve-live-agent"
}

variable "artifact_registry_repo" {
  description = "Artifact Registry Docker repository ID."
  type        = string
  default     = "atelier-verve"
}

variable "firestore_database" {
  description = "Dedicated Firestore Native database ID (isolated from the default database)."
  type        = string
  default     = "atelier-verve"
}

variable "model_armor_template_id" {
  description = "Google Cloud Model Armor template ID for prompt/response/tool screening."
  type        = string
  default     = "atelier-verve-guardrail"
}

variable "container_image" {
  description = "Full container image URI deployed to Cloud Run (e.g., us-central1-docker.pkg.dev/PROJECT/atelier-verve/atelier-verve-live-agent:latest)."
  type        = string
}

variable "min_instances" {
  description = "Minimum number of Cloud Run instances (0 scales to zero when idle)."
  type        = number
  default     = 0
}

variable "max_instances" {
  description = "Maximum number of Cloud Run instances."
  type        = number
  default     = 3
}

variable "max_instance_request_concurrency" {
  description = "Maximum concurrent HTTP/WebSocket requests per Cloud Run instance."
  type        = number
  default     = 20
}

variable "invoker_iam_disabled" {
  description = "Disable Cloud Run IAM invoker check (equivalent to --no-invoker-iam-check) when relying on the app's Secret Manager-backed login gate. Works under org policies restricting allUsers IAM bindings."
  type        = bool
  default     = true
}

variable "allowed_origins" {
  description = "Optional comma-separated explicit CORS origins. Defaults to the Cloud Run service URL when empty (never wildcard '*')."
  type        = string
  default     = ""
}

variable "enable_custom_media_upload" {
  description = "Allow ephemeral, in-memory custom avatar/voice uploads during a session."
  type        = bool
  default     = true
}

# --- Vertex AI Agent Engine (Sessions & Memory Bank) ---

variable "agent_engine_id" {
  description = "Optional existing Vertex AI Agent Engine (Reasoning Engine) numeric ID. Leave empty to provision one via Terraform."
  type        = string
  default     = ""
}

variable "create_agent_engine" {
  description = "Provision an empty Vertex AI Reasoning Engine resource for ADK Sessions and Memory Bank when agent_engine_id is empty."
  type        = bool
  default     = true
}

# --- Strategic Model Routing (all public GA) ---

variable "model_location" {
  description = "Endpoint location for non-live Gemini models (global, us, or eu)."
  type        = string
  default     = "global"
}

variable "live_model_location" {
  description = "Endpoint location for Gemini 3.8 Live (us-central1, us, eu, or asia-south1)."
  type        = string
  default     = "us-central1"
}

variable "live_model_id" {
  description = "Gemini Live Avatar model ID."
  type        = string
  default     = "gemini-3.8-live"
}

variable "fast_model_id" {
  description = "Fast Gemini model ID for text coordination, catalog, concierge, critic, and formatting."
  type        = string
  default     = "gemini-4-hydrogen"
}

variable "planning_model_id" {
  description = "Planning Gemini model ID for multi-constraint wardrobe curation."
  type        = string
  default     = "gemini-4-neon"
}

variable "lightweight_model_id" {
  description = "Lightweight Gemini model ID for history compaction and async memory extraction."
  type        = string
  default     = "gemini-3.5-flash-lite"
}

variable "embedding_model_id" {
  description = "Embedding model ID for catalog vector search."
  type        = string
  default     = "gemini-embedding-001"
}

variable "embedding_dimension" {
  description = "Vector embedding dimensionality for Firestore flat vector index."
  type        = number
  default     = 768
}

# --- Guardrails & Policy ---

variable "model_armor_block_on_failure" {
  description = "Fail closed if Model Armor screening fails."
  type        = bool
  default     = true
}

variable "dlp_enabled" {
  description = "Enable Google Cloud Sensitive Data Protection (Cloud DLP) for async memory PII redaction."
  type        = bool
  default     = true
}

variable "max_discount_percent" {
  description = "Hard house-policy discount ceiling enforced by guardrails."
  type        = number
  default     = 30
}

variable "hitl_discount_threshold_percent" {
  description = "Discount percentage above which explicit Human-in-the-Loop confirmation is required."
  type        = number
  default     = 15
}

# --- Optional GitHub Actions Workload Identity Federation (WIF) ---

variable "enable_github_wif" {
  description = "Provision a GitHub Actions Workload Identity Federation pool, OIDC provider, and deployer service account."
  type        = bool
  default     = false
}

variable "github_repository_owner" {
  description = "GitHub organization or username (required when enable_github_wif = true)."
  type        = string
  default     = ""
}

variable "github_repository_name" {
  description = "GitHub repository name (required when enable_github_wif = true)."
  type        = string
  default     = "atelier-verve-live-agent"
}
