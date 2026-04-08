# ── GCS: main data bucket ──────────────────────────────────────────────────
resource "google_storage_bucket" "data" {
  name                        = "${var.project_id}-amc-data"
  location                    = var.region
  force_destroy               = false
  uniform_bucket_level_access = true

  # Versioning keeps full history of every output_json/, output_xlsx/,
  # scheme_results/ write — the durable history requirement
  versioning { enabled = true }

  lifecycle_rule {
    condition { age = 365 }
    action    { type = "Delete" }
  }
}

# ── GCS: Terraform state bucket ────────────────────────────────────────────
resource "google_storage_bucket" "tf_state" {
  name                        = "${var.project_id}-tf-state"
  location                    = var.region
  uniform_bucket_level_access = true
  versioning                  { enabled = true }
}

# ── Artifact Registry ──────────────────────────────────────────────────────
resource "google_artifact_registry_repository" "app" {
  repository_id = "amc-app"
  location      = var.region
  format        = "DOCKER"
  description   = "AMC Extraction App — Docker images"
}

# ── Service Account for Cloud Run ─────────────────────────────────────────
resource "google_service_account" "cloudrun_sa" {
  account_id   = "amc-cloudrun-sa"
  display_name = "AMC Cloud Run Service Account"
}

resource "google_storage_bucket_iam_member" "cloudrun_gcs" {
  bucket = google_storage_bucket.data.name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

# ── Secret Manager: shells only — values added manually via gcloud ─────────
# Secret ID "google-api-key" maps to env var GOOGLE_API_KEY (Gemini key)
resource "google_secret_manager_secret" "google_api_key" {
  secret_id = "google-api-key"
  replication { auto {} }
}

# Secret ID "langsmith-api-key" maps to env var LANGSMITH_API_KEY
resource "google_secret_manager_secret" "langsmith_api_key" {
  secret_id = "langsmith-api-key"
  replication { auto {} }
}

resource "google_secret_manager_secret_iam_member" "sa_google_api_key" {
  secret_id = google_secret_manager_secret.google_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

resource "google_secret_manager_secret_iam_member" "sa_langsmith_key" {
  secret_id = google_secret_manager_secret.langsmith_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.cloudrun_sa.email}"
}

# ── Cloud Run v2 service ───────────────────────────────────────────────────
resource "google_cloud_run_v2_service" "app" {
  name     = "amc-extraction-api"
  location = var.region

  template {
    service_account = google_service_account.cloudrun_sa.email

    containers {
      image = "${var.region}-docker.pkg.dev/${var.project_id}/amc-app/amc-extraction-api:latest"

      resources {
        limits = {
          # pdfplumber (garbled-page detection) is memory-heavy
          memory = "4Gi"
          cpu    = "2"
        }
      }

      # Plain env vars — match exactly the .env keys every module load_dotenv() reads
      env { name = "GCS_BUCKET_NAME";    value = google_storage_bucket.data.name }
      env { name = "LANGSMITH_PROJECT";  value = "amc-agent" }
      env { name = "LANGSMITH_TRACING";  value = "true" }

      # Secret-sourced env vars
      env {
        name = "GOOGLE_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.google_api_key.secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "LANGSMITH_API_KEY"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.langsmith_api_key.secret_id
            version = "latest"
          }
        }
      }
    }

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }
  }

  depends_on = [
    google_secret_manager_secret_iam_member.sa_google_api_key,
    google_secret_manager_secret_iam_member.sa_langsmith_key,
  ]
}

# ── Public access (frontend is served by this same Cloud Run service) ──────
resource "google_cloud_run_v2_service_iam_member" "public" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.app.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ── Outputs ────────────────────────────────────────────────────────────────
output "cloud_run_url"          { value = google_cloud_run_v2_service.app.uri }
output "bucket_name"            { value = google_storage_bucket.data.name }
output "artifact_registry_repo" { value = "${var.region}-docker.pkg.dev/${var.project_id}/amc-app" }
