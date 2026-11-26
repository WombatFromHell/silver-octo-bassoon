# Ansible Testing Guide

## Overview

This project includes a comprehensive test harness for validating roles independently and together.

## Quick Start

```bash
# Run all tests in check mode (dry-run)
./test.sh all --check

# Test a specific role
./test.sh base --check

# Run with verbose output
./test.sh flatpak --check --verbose
```

## Test Types

### 1. Role Tests (`tests/test_*_role.yml`)

Test individual roles in isolation:

```bash
# Test base role
ansible-playbook tests/test_base_role.yml --check

# Test flatpak role
ansible-playbook tests/test_flatpak_role.yml --check

# Test btrfs role
ansible-playbook tests/test_btrfs_role.yml --check --diff
```

### 2. Smoke Test (`tests/test_all_roles.yml`)

Run all roles in sequence to catch integration issues:

```bash
ansible-playbook tests/test_all_roles.yml --check
```

### 3. Preflight Test (`plays/preflight.yml`)

Validate system prerequisites before making changes:

```bash
ansible-playbook plays/preflight.yml
```

### 4. Verification Test (`plays/verify.yml`)

Check actual system state against expected configuration:

```bash
ansible-playbook plays/verify.yml
```

### 5. Idempotency Test (`tests/test_idempotency.yml`)

Verify roles report 0 changes on second run (critical Ansible best practice):

```bash
# Run it twice: pass 1 applies, pass 2 must report changed=0
ansible-playbook tests/test_idempotency.yml
ansible-playbook tests/test_idempotency.yml

# Via test runner
./test.sh idempotency

# Via run.sh
./run.sh --idempotency
```

**What it does:**
1. Run it once: all roles apply their changes
2. Run it again: Ansible aggregates stats per invocation, so idempotency only shows
   up across two separate runs
3. Check the second run's recap: `changed=0` means idempotent, `changed>0` means issues

**How to verify results:**
- Look at the "PLAY RECAP" line of the second run
- `localhost : ok=XX  changed=0  unreachable=0  failed=0` = PASS
- `localhost : ok=XX  changed=N  unreachable=0  failed=0` = FAIL (N changes detected)

### 5. End-to-End VM Test (`nix run .#test`)

Deploys the roles into a disposable Arch qemu guest, applies the playbook twice, and
exits non-zero if the second pass reports changes. No root: `/dev/kvm` is world-writable and
slirp forwards host `127.0.0.1:2222` to the guest, so nothing is exported or privileged.

The guest is pointed at throwaway secrets in `tests/e2e/fixtures/` (mock GPG key, SSH keys,
vault) via `inventory/host_vars/e2e-arch.yml`, so the gpg/ssh key paths run instead of
being skipped. Never reuse those files for anything real.

```bash
nix run .#test                              # idempotency gate (Arch guest)
nix run .#test -- tests/test_all_roles.yml -e enable_nix=true
nix run .#test-fedora                       # same gate on Fedora Cloud Base
nix run .#vm-up                             # boot and leave the VM up for debugging
nix run .#vm-up-fedora                      # ditto, Fedora guest
./test.sh e2e                               # same gate via the runner
```

The guest image is pinned in `flake.nix` (a fixed-output `fetchurl`), so every run tests the
same bits; each run boots a qcow2 overlay backed by that read-only store path and deletes it
on exit, so the base can never be mutated. Overlay, seed ISO, ssh key and logs live in
`/var/mnt/data0/temp/.ansible-root/e2e`. Arch publishes its cloud image nightly, so re-pin
the url + hash in `flake.nix` when a fresh fetch 404s. The Arch guest runs base's pacman
path and the Arch-gated roles; `.#test-fedora` boots Fedora **Cloud Base 45** (44 is
deprecated), where `arch_based` is false, so the non-Arch branches run. Ansible targets
`/usr/bin/python3.14` there because Fedora 45's own `python3` is 3.15, which the pinned
ansible-core 2.21.5 cannot run module payloads on. Neither guest is ostree, so the Bazzite
profile is not exercised: Fedora's published ostree qcow2 (Silverblue/Kinoite) ships no
credentials at all, so it cannot be logged into.

## Test Runner

Use the included test runner script:

```bash
# Show help
./test.sh --help

# Test all roles
./test.sh all

# Test specific role with verbose output
./test.sh base --verbose

# Actually run (not dry-run) - BE CAREFUL
./test.sh base --run
```

## Testing Best Practices

### 1. Always Test in Check Mode First

```bash
# Before applying changes
ansible-playbook site.yml --check

# Review what will change
ansible-playbook site.yml --check --diff
```

### 2. Test Individual Roles After Changes

```bash
# After modifying base role
./test.sh base --check
```

### 3. Run Full Smoke Test Before Commits

```bash
# Before committing changes
./test.sh all --check
ansible-lint
```

### 4. Use Verification Play for Drift Detection

```bash
# Check if system matches expected state
ansible-playbook plays/verify.yml
```

## Test Coverage

| Test Type | File | Status |
|-----------|------|--------|
| Role Tests | `tests/test_*_role.yml` | ✅ |
| Smoke Test | `tests/test_all_roles.yml` | ✅ |
| Idempotency | `tests/test_idempotency.yml` | ✅ |
| Preflight | `plays/preflight.yml` | ✅ |
| Verification | `plays/verify.yml` | ✅ |

## CI/CD Integration

Add to your CI pipeline:

```yaml
# Example GitHub Actions
- name: Lint Ansible
  run: ansible-lint

- name: Test Ansible Roles
  run: ./test.sh all --check

- name: Syntax Check
  run: ansible-playbook --syntax-check site.yml
```

## Troubleshooting

### Test Fails in Check Mode

Some tasks don't support check mode properly. Look for:
- `check_mode: false` tasks
- Commands that don't use `changed_when`
- Scripts that always report changed

### Role-Specific Failures

1. Check role has `defaults/main.yml`
2. Verify all required variables are defined in test
3. Run with `--diff` to see what would change

### False Positives in Verification

The verify play may report issues for:
- Optional features not enabled
- Host-specific configurations
- Expected drift (e.g., package updates)

### Idempotency Test Failures

If the idempotency test fails, look for:

1. **Tasks without `changed_when`:** Commands that always report changed
   ```yaml
   - name: Bad example
     ansible.builtin.command: /usr/bin/my-script
     # Missing: changed_when: result.rc == 0
   ```

2. **Tasks that always run:** Missing `creates` or `creates_dir` for file operations

3. **Improper state checking:** Not checking current state before making changes

4. **Debug tasks with `changed_when: true`:** Should be `changed_when: false`

## Adding New Tests

1. Create `tests/test_<role>_role.yml` based on existing templates
2. Add role to `tests/test_all_roles.yml`
3. Update test runner `test.sh`
4. Document in this file
