# Oracle Cloud evaluation environment

Terraform provisions a CPU evaluation runner, restricted SSH ingress, private versioned Object
Storage, and a create-only artifact-writing instance identity. An optional private GPU server runs
a digest-pinned vLLM image and commit-pinned public model. GPU and scheduled work default to off.
No cloud resources are created by repository tests.

## Choose the deployment profile

The default `VM.Standard.A1.Flex` runner is ARM and performs dataset preparation, static scanning,
HTTP inference orchestration, and reporting. It does not serve an 8B model. Supply an existing
private/reachable model endpoint, or explicitly enable the GPU profile. Use an ARM Ubuntu 24.04
image with A1; use an x86 Ubuntu image when selecting E4/E5. Pin image OCIDs rather than searching
for the latest image on every apply.

GPU mode creates a separately billed GPU instance, 200 GB boot disk and NAT gateway. It requires
regional capacity, quota, a GPU-ready image with working driver, `/usr/bin/docker`, NVIDIA Container
Toolkit, and a verified immutable vLLM container digest. Driver installation is deliberately not
guessed by cloud-init. Check `nvidia-smi` and Docker GPU access in that image first. Ensure its host
firewall permits TCP 8001 from the runner subnet. The model must be public/ungated; no Hugging Face
token is embedded in metadata. Context length and model memory must fit the selected GPU.

There is no promise of free capacity. Stopping compute does not remove storage and networking
charges, and billing rules differ by shape. Check OCI prices and tenancy quotas before applying.
This module is not a spending cap. Budgets/alerts and a teardown policy remain operator duties.

## Validate and plan

Install Terraform >=1.7 (mock tests require 1.7; the module itself supports 1.6) and configure an
OCI API-key profile on the operator machine. Do not store private keys or model credentials here.
IAM permissions are needed to create a dynamic group in the tenancy and a policy in the selected
compartment, in addition to compute/network/storage permissions.

```bash
cd infra/oci
cp terraform.tfvars.example terraform.tfvars
# Fill region, tenancy, compartment, AD, image, public key and your current IPv4 /32.
terraform init
terraform fmt -check -recursive
terraform validate
terraform test
terraform plan -out=evaluation.tfplan
```

Review the plan and estimated costs before `terraform apply evaluation.tfplan`. No apply is part
of setup verification. The provider lock file is committed. Authenticate using the OCI profile,
not Terraform input variables containing private keys. State is local by default; protect it with
filesystem permissions, encryption and backups. For collaboration, configure an approved remote
backend with locking before the first apply. Never commit state or saved plans.

The only public ingress is SSH from `admin_cidr`. GPU inference accepts traffic only from the
runner security group. The GPU has no public IP and receives no artifact-writing identity.
Legacy instance metadata endpoints are disabled. Subnet security lists grant no implicit access.
Outbound access is allowed for dependency/model downloads; this is not an untrusted-code sandbox.

## Install the evaluator

Wait for `sudo cloud-init status --wait` on the runner and inspect failures before proceeding.
Provisioning creates `/opt/triagelens`, a non-login evaluator account, a pinned bootstrap `uv`,
and a systemd service/timer. It does not clone a moving branch or automatically run experiments.

Transfer a reviewed source snapshot containing the new evaluator and corpus. If using a Git
checkout, explicitly check out an immutable commit and record it; uncommitted changes must be
included in the transferred snapshot. Keep source owned by the evaluator:

```bash
sudo install -d -o evaluator -g evaluator /opt/triagelens/checkout
# Transfer the reviewed repository snapshot into that directory.
cd /opt/triagelens/checkout
sudo -u evaluator /opt/triagelens/bootstrap/bin/uv sync \
  --project backend --locked --group eval --python 3.13

sudo -u evaluator env PYTHONPATH=backend:. backend/.venv/bin/python -m evaluation.reviewbench inspect \
  --dataset evaluation/benchmarks/reviewbench/v1
```

Prepare the chosen split/cases using the evaluator's
[instructions](../../evaluation/reviewbench/README.md). Copy an experiment config to
`/opt/triagelens/configs/experiment.json`, replace the model revision placeholder, and choose the
case roster/repeat count. Start with the two-case SAST smoke experiment. Runtime model configuration
must match the actual server's model and schema support.

Create `/etc/triagelens/evaluation.env` as `root:evaluator`, mode `0640`:

```dotenv
EVAL_DATASET=/opt/triagelens/checkout/evaluation/benchmarks/reviewbench/v1
EVAL_PREPARED=/opt/triagelens/checkout/evaluation/work/prepared
EVAL_CONFIG=/opt/triagelens/configs/experiment.json
EVAL_RUNS=/opt/triagelens/runs
VLLM_BASE_URL=http://REPLACE_WITH_PRIVATE_GPU_IP:8001/v1
```

For an external endpoint, use TLS or an SSH tunnel unless the connection is within a trusted
private network. Add `VLLM_API_KEY` directly to this protected runtime file if required. Terraform
never reads it. Do not put credentials in tfvars, user-data, command-line arguments, or Git.

Run manually:

```bash
sudo systemctl start triagelens-eval.service
sudo journalctl -u triagelens-eval.service -f
```

Each invocation creates a unique evidence directory. Missing/inaccessible prepared inputs remain
error records. The service has an eight-hour timeout, memory/CPU limits, no privilege escalation,
and write access limited to `/opt/triagelens` plus its private temporary directory. It does not run
target project tests, dependency installation hooks, or model-generated code.

## Persist evidence

The local run directory is always retained. To enable uploads, install a reviewed, pinned OCI CLI
version at an absolute path and add these fields to the runtime environment file:

```dotenv
EVAL_BUCKET=REPLACE_WITH_TERRAFORM_ARTIFACT_BUCKET
EVAL_NAMESPACE=REPLACE_WITH_TERRAFORM_NAMESPACE
OCI_BIN=/opt/triagelens/oci-cli/bin/oci
```

Uploads use [instance principals](https://docs.oracle.com/en-us/iaas/Content/Identity/Tasks/callingservicesfrominstances.htm),
unique object names, and conditional create requests. The policy grants only `OBJECT_CREATE` in
one bucket; it does not grant read, overwrite or deletion. Downloading evidence requires the
operator's separate identity. Keep credentials and unrelated privileged workloads off this runner.
Any process able to access its instance identity may use its limited object-creation permission.

The bucket is private and versioned, with `prevent_destroy=true`. This is deletion protection in
Terraform, not WORM retention or protection against a tenancy administrator. No automatic retention
deletion is configured; monitor storage growth. To intentionally remove the entire environment,
export evidence first, remove the bucket's lifecycle protection in a reviewed change, then plan
teardown. Do not remove protection merely to make an unrelated infrastructure update succeed.

## Periodic experiments

The timer defaults to disabled. After one successful manual run, set `enable_schedule=true` in a
reviewed Terraform change, or enable `triagelens-eval.timer` manually. Its default schedule is Sunday
03:00 UTC, with up to five minutes of jitter. A systemd oneshot service cannot overlap itself.
Scheduled configs must use the development split; the wrapper rejects calibration and test configs.
Schedules invoke inference and may incur endpoint costs. Disable the timer before changing models,
budgets, or tearing down inference infrastructure.

Judging is a separate human-reviewed step. The scheduler never invents judgments, publishes scores,
or treats a completed run as a passing security assessment. Transfer evidence back to your workstation
and use `queue`, `score`, `calibrate`, and `compare` as documented by the evaluator.

## Verification boundaries

`terraform validate` checks the real provider schema. `terraform test` uses mocked providers to
check CPU defaults, private GPU access, immutable GPU inputs and rejection of public SSH. These
tests do not prove image compatibility, IAM availability, GPU capacity, cloud-init execution,
network connectivity or model quality. Those require an authorized deployment and live smoke run.

References: [OCI instance resource](https://registry.terraform.io/providers/oracle/oci/latest/docs/resources/core_instance),
[Object Storage resource](https://registry.terraform.io/providers/oracle/oci/latest/docs/resources/objectstorage_bucket).
