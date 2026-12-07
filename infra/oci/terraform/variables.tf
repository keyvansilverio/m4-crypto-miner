variable "compartment_ocid" {
  description = "OCID do compartment (ou tenancy OCID raiz) onde os recursos Always Free serão criados"
  type        = string

  validation {
    condition     = length(trimspace(var.compartment_ocid)) > 0
    error_message = "compartment_ocid não pode ser vazio."
  }
}

variable "region" {
  description = "Região OCI Home Region (ex: us-ashburn-1, sa-saopaulo-1)"
  type        = string
  default     = "us-ashburn-1"
}

variable "config_file_profile" {
  description = "Nome do profile em ~/.oci/config criado via oci session authenticate ou oci setup config"
  type        = string
  default     = "compara-food"
}

variable "auth_type" {
  description = "Modo de autenticação do provider OCI: SecurityToken ou ApiKey"
  type        = string
  default     = "SecurityToken"

  validation {
    condition     = contains(["SecurityToken", "ApiKey"], var.auth_type)
    error_message = "auth_type deve ser 'SecurityToken' ou 'ApiKey'."
  }
}

variable "project_name" {
  description = "Prefixo identificador dos recursos do M4 Crypto Miner Control-Plane"
  type        = string
  default     = "m4-crypto-miner"

  validation {
    condition     = can(regex("^[a-z0-9-]+$", var.project_name))
    error_message = "project_name deve conter apenas letras minúsculas, números e hífens."
  }
}

variable "deployment_mode" {
  description = "Topologia Always Free para o Control-Plane (sem mineração na OCI): micro_single (1x VM.Standard.E2.1.Micro) ou ampere_single (1x VM.Standard.A1.Flex)"
  type        = string
  default     = "micro_single"

  validation {
    condition     = contains(["micro_single", "ampere_single"], var.deployment_mode)
    error_message = "deployment_mode deve ser 'micro_single' ou 'ampere_single'."
  }
}

variable "availability_domain_index" {
  description = "Índice do Availability Domain na região (0, 1 ou 2)"
  type        = number
  default     = 0

  validation {
    condition     = var.availability_domain_index >= 0 && var.availability_domain_index <= 2
    error_message = "availability_domain_index deve estar entre 0 e 2."
  }
}

variable "instance_ocpus" {
  description = "Quantidade de OCPUs Ampere A1 quando deployment_mode = ampere_single (Always Free até 4)"
  type        = number
  default     = 2

  validation {
    condition     = var.instance_ocpus >= 1 && var.instance_ocpus <= 4 && floor(var.instance_ocpus) == var.instance_ocpus
    error_message = "instance_ocpus deve ser um inteiro entre 1 e 4 dentro do limite Always Free."
  }
}

variable "instance_memory_in_gbs" {
  description = "Memória RAM em GB para Ampere A1 quando deployment_mode = ampere_single (Always Free até 24 GB)"
  type        = number
  default     = 12

  validation {
    condition     = var.instance_memory_in_gbs >= 1 && var.instance_memory_in_gbs <= 24
    error_message = "instance_memory_in_gbs deve estar entre 1 e 24 GB dentro do limite Always Free."
  }
}

variable "boot_volume_size_in_gbs" {
  description = "Tamanho do Boot Volume da VM Control-Plane em GB (Always Free: 50 a 200 GB)"
  type        = number
  default     = 50

  validation {
    condition     = var.boot_volume_size_in_gbs >= 50 && var.boot_volume_size_in_gbs <= 200
    error_message = "boot_volume_size_in_gbs deve estar entre 50 e 200 GB (limite Always Free)."
  }
}

variable "ssh_public_key_path" {
  description = "Caminho da chave pública SSH autorizada na VM Control-Plane"
  type        = string
  default     = "~/.ssh/id_ed25519.pub"
}

variable "ssh_allowed_cidr" {
  description = "Bloco CIDR permitido para acesso SSH (substitua pelo seu IP público /32 no terraform.tfvars)"
  type        = string
  default     = "203.0.113.0/32"

  validation {
    condition     = can(cidrhost(var.ssh_allowed_cidr, 0)) && var.ssh_allowed_cidr != "0.0.0.0/0"
    error_message = "ssh_allowed_cidr deve ser um bloco CIDR IPv4 válido e nunca 0.0.0.0/0."
  }
}
