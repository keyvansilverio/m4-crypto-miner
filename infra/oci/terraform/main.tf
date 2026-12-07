data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_core_images" "ubuntu_arm64" {
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.A1.Flex"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

data "oci_core_images" "ubuntu_amd64" {
  compartment_id           = var.compartment_ocid
  operating_system         = "Canonical Ubuntu"
  operating_system_version = "24.04"
  shape                    = "VM.Standard.E2.1.Micro"
  sort_by                  = "TIMECREATED"
  sort_order               = "DESC"
}

data "oci_objectstorage_namespace" "ns" {
  compartment_id = var.compartment_ocid
}

locals {
  ad_name = data.oci_identity_availability_domains.ads.availability_domains[var.availability_domain_index].name
}

resource "oci_core_vcn" "main" {
  compartment_id = var.compartment_ocid
  cidr_blocks    = ["10.0.0.0/16"]
  display_name   = "${var.project_name}-vcn"
  dns_label      = "m4miner"
}

resource "oci_core_internet_gateway" "igw" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-igw"
  enabled        = true
}

resource "oci_core_route_table" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-public-rt"

  route_rules {
    destination       = "0.0.0.0/0"
    destination_type  = "CIDR_BLOCK"
    network_entity_id = oci_core_internet_gateway.igw.id
  }
}

resource "oci_core_security_list" "public" {
  compartment_id = var.compartment_ocid
  vcn_id         = oci_core_vcn.main.id
  display_name   = "${var.project_name}-public-sl"

  # Egress explícito apenas para portas necessárias do Control-Plane (sem protocol = "all" irrestrito)
  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "6"
    stateless   = false
    description = "Outbound HTTPS (ACME Let's Encrypt, Docker/APT, OCI Object Storage)"
    tcp_options {
      min = 443
      max = 443
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "6"
    stateless   = false
    description = "Outbound HTTP (APT/OCSP/ACME HTTP-01)"
    tcp_options {
      min = 80
      max = 80
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "17"
    stateless   = false
    description = "Outbound DNS (UDP)"
    udp_options {
      min = 53
      max = 53
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "6"
    stateless   = false
    description = "Outbound DNS (TCP)"
    tcp_options {
      min = 53
      max = 53
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "17"
    stateless   = false
    description = "Outbound NTP time sync"
    udp_options {
      min = 123
      max = 123
    }
  }

  # Egress stateless para tráfego de retorno das regras ingress stateless (CKV_OCI_17)
  egress_security_rules {
    destination = var.ssh_allowed_cidr
    protocol    = "6"
    stateless   = true
    description = "Stateless return traffic for SSH"
    tcp_options {
      min = 1024
      max = 65535
      source_port_range {
        min = 22
        max = 22
      }
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "6"
    stateless   = true
    description = "Stateless return traffic for HTTP"
    tcp_options {
      min = 1024
      max = 65535
      source_port_range {
        min = 80
        max = 80
      }
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "6"
    stateless   = true
    description = "Stateless return traffic for HTTPS"
    tcp_options {
      min = 1024
      max = 65535
      source_port_range {
        min = 443
        max = 443
      }
    }
  }

  egress_security_rules {
    destination = "0.0.0.0/0"
    protocol    = "1"
    stateless   = true
    description = "ICMP Path MTU discovery egress"
    icmp_options {
      type = 3
      code = 4
    }
  }

  ingress_security_rules {
    protocol    = "6"
    source      = var.ssh_allowed_cidr
    stateless   = true
    description = "SSH access (restricted CIDR)"
    tcp_options {
      min = 22
      max = 22
    }
  }

  ingress_security_rules {
    protocol    = "6"
    source      = "0.0.0.0/0"
    stateless   = true
    description = "HTTP (Caddy ACME HTTP-01 & redirect)"
    tcp_options {
      min = 80
      max = 80
    }
  }

  ingress_security_rules {
    protocol    = "6"
    source      = "0.0.0.0/0"
    stateless   = true
    description = "HTTPS Control-Plane API & Dashboard"
    tcp_options {
      min = 443
      max = 443
    }
  }

  ingress_security_rules {
    protocol    = "1"
    source      = "0.0.0.0/0"
    stateless   = true
    description = "ICMP Path MTU discovery"
    icmp_options {
      type = 3
      code = 4
    }
  }
}

resource "oci_core_subnet" "public" {
  compartment_id             = var.compartment_ocid
  vcn_id                     = oci_core_vcn.main.id
  cidr_block                 = "10.0.20.0/24"
  display_name               = "${var.project_name}-public-subnet"
  dns_label                  = "public"
  route_table_id             = oci_core_route_table.public.id
  security_list_ids          = [oci_core_security_list.public.id]
  prohibit_public_ip_on_vnic = false
}

# Control-Plane Always Free: 1x VM.Standard.E2.1.Micro (default, sem mineração na OCI)
resource "oci_core_instance" "control_micro" {
  count               = var.deployment_mode == "micro_single" ? 1 : 0
  availability_domain = local.ad_name
  compartment_id      = var.compartment_ocid
  display_name        = "${var.project_name}-control-vm"
  shape               = "VM.Standard.E2.1.Micro"

  create_vnic_details {
    subnet_id        = oci_core_subnet.public.id
    assign_public_ip = true
    display_name     = "${var.project_name}-control-vnic"
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu_amd64.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  launch_options {
    network_type                        = "PARAVIRTUALIZED"
    is_pv_encryption_in_transit_enabled = true
  }

  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  metadata = {
    ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path)))
    user_data           = base64encode(file("${path.module}/cloud-init.yaml"))
  }

  preserve_boot_volume = false
}

# Alternativa Always Free: 1x VM.Standard.A1.Flex (Control-Plane ARM64, sem mineração na OCI)
resource "oci_core_instance" "control_ampere" {
  count               = var.deployment_mode == "ampere_single" ? 1 : 0
  availability_domain = local.ad_name
  compartment_id      = var.compartment_ocid
  display_name        = "${var.project_name}-control-arm64-vm"
  shape               = "VM.Standard.A1.Flex"

  shape_config {
    ocpus         = var.instance_ocpus
    memory_in_gbs = var.instance_memory_in_gbs
  }

  create_vnic_details {
    subnet_id        = oci_core_subnet.public.id
    assign_public_ip = true
    display_name     = "${var.project_name}-control-arm64-vnic"
  }

  source_details {
    source_type             = "image"
    source_id               = data.oci_core_images.ubuntu_arm64.images[0].id
    boot_volume_size_in_gbs = var.boot_volume_size_in_gbs
  }

  launch_options {
    network_type                        = "PARAVIRTUALIZED"
    is_pv_encryption_in_transit_enabled = true
  }

  instance_options {
    are_legacy_imds_endpoints_disabled = true
  }

  metadata = {
    ssh_authorized_keys = trimspace(file(pathexpand(var.ssh_public_key_path)))
    user_data           = base64encode(file("${path.module}/cloud-init.yaml"))
  }

  preserve_boot_volume = false
}

resource "oci_objectstorage_bucket" "backups" {
  #checkov:skip=CKV_OCI_9:OCI Vault CMK requires paid KMS resources beyond Always Free scope; bucket uses Oracle-managed encryption at rest plus client-side AES-256-CBC-PBKDF2 encryption in backup-ledger.sh
  compartment_id        = var.compartment_ocid
  namespace             = data.oci_objectstorage_namespace.ns.namespace
  name                  = "${var.project_name}-backups"
  access_type           = "NoPublicAccess"
  storage_tier          = "Standard"
  versioning            = "Enabled"
  object_events_enabled = true
}

resource "oci_objectstorage_object_lifecycle_policy" "backups_retention" {
  namespace = data.oci_objectstorage_namespace.ns.namespace
  bucket    = oci_objectstorage_bucket.backups.name

  rules {
    action      = "DELETE"
    is_enabled  = true
    name        = "expire-old-backup-versions"
    target      = "previous-object-versions"
    time_amount = 30
    time_unit   = "DAYS"
  }
}
