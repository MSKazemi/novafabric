# Offline tests for the GCP example: a configuration change must never take the
# capsules with it.
#
# The Google provider is MOCKED: OpenTofu never starts the real provider, so no
# credential is read and no Google Cloud API is called. `command = apply` below
# only records fake objects in the test's own temporary state.
#
# Mock providers do not model provider-side replacement, so these tests assert
# the inputs to that decision: after creation the VM ignores its user-data
# metadata, and the data disk keeps its identity and size whatever changes in
# the host configuration.

mock_provider "google" {
  # Fixed IDs, so a later run can tell the same object from a replaced one
  # (a replaced object's ID is unknown at plan time).
  mock_resource "google_compute_instance" {
    defaults = {
      instance_id = "1234567890123456789"
    }
  }

  mock_resource "google_compute_disk" {
    defaults = {
      id = "projects/example-project/zones/europe-west8-a/disks/novafabric-data"
    }
  }
}

variables {
  project_id         = "example-project"
  region             = "europe-west8"
  zone               = "europe-west8-a"
  network            = "novafabric-net"
  subnetwork         = "novafabric-subnet"
  novafabric_version = "0.109.0"
  # false only so that the test can clean up its own mock objects; the
  # default (true) protects the disk with prevent_destroy.
  keep_disk_on_destroy = false
}

run "create" {
  command = apply

  assert {
    condition     = strcontains(google_compute_instance.server.metadata["user-data"], "/dev/disk/by-id/google-novafabric-data")
    error_message = "the host must mount the data disk by its stable device name."
  }

  assert {
    condition     = google_compute_instance.server.attached_disk[0].device_name == "novafabric-data" && google_compute_instance.server.attached_disk[0].source == google_compute_disk.data.id
    error_message = "the data disk must be attached under the device name the host mounts."
  }

  assert {
    condition     = google_compute_instance.server.boot_disk[0].initialize_params[0].size == 20
    error_message = "the boot disk holds only the OS (os_disk_gib)."
  }
}

run "a_hostname_or_oidc_change_keeps_the_vm_and_the_disk" {
  command = plan

  variables {
    public_hostname = "nova.internal.example"
    oidc_issuer_url = "https://login.example.com"
    oidc_audience   = "novafabric"
  }

  assert {
    condition     = !strcontains(google_compute_instance.server.metadata["user-data"], "nova.internal.example")
    error_message = "user-data must be ignored after creation; the change is applied on the host instead."
  }

  assert {
    condition     = google_compute_instance.server.instance_id == "1234567890123456789"
    error_message = "a configuration change must not replace the VM."
  }

  assert {
    condition     = google_compute_disk.data.id == "projects/example-project/zones/europe-west8-a/disks/novafabric-data" && google_compute_disk.data.size == 50
    error_message = "a configuration change must not touch the data disk."
  }
}

run "a_version_change_keeps_the_disk" {
  command = plan

  variables {
    novafabric_version = "0.110.0"
  }

  assert {
    condition     = !strcontains(google_compute_instance.server.metadata["user-data"], "0.110.0")
    error_message = "an upgrade is applied on the host, not by re-rendering user-data."
  }

  assert {
    condition     = google_compute_disk.data.id == "projects/example-project/zones/europe-west8-a/disks/novafabric-data"
    error_message = "an upgrade must not touch the data disk."
  }
}
