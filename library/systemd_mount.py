import contextlib
import glob
import os
import re

from ansible.module_utils.basic import AnsibleModule


def run_systemctl(module, args, check_rc=True):
    """Run systemctl with each argument as its own argv element."""
    return module.run_command(["systemctl", *args], check_rc=check_rc)


def unit_exists(module, unit_name):
    """True when systemd has this unit loaded (matched on the UNIT column)."""
    rc, stdout, _ = run_systemctl(
        module,
        ["list-units", "--all", "--no-legend", "--no-pager", unit_name],
        check_rc=False,
    )
    if rc != 0:
        return False
    return any(
        line.split(maxsplit=1)[0] == unit_name
        for line in stdout.splitlines()
        if line.strip()
    )


def check_mount_device(module, mount_file):
    if not os.path.isfile(mount_file) or not os.access(mount_file, os.R_OK):
        module.fail_json(
            msg=f"Error: File '{mount_file}' does not exist or is unreadable!"
        )
        return False

    for line in open(mount_file, "r"):
        if re.match(r"^\s*What=", line):
            device_path = line.split("=", 1)[1].strip()
            # A network share has no local device to read, so it is always valid.
            return device_path.startswith("//") or os.path.exists(device_path)

    module.fail_json(msg=f"Error: Could not find 'What=' line in {mount_file}!")
    return False


def read_unit_text(module, path):
    """Read a unit file; an unreadable one fails the module instead of crashing."""
    try:
        with open(path, "r") as f:
            return f.read()
    except OSError as e:
        module.fail_json(msg=f"Failed to read unit file {path}: {e}")
        return ""


def filter_mount_unit(module, tgt):
    basename = os.path.basename(tgt)
    if basename.endswith(".automount"):
        mount_file = tgt[: -len(".automount")] + ".mount"
        if os.path.isfile(mount_file) and check_mount_device(module, mount_file):
            return [basename, os.path.basename(mount_file)]
    elif basename.endswith(".mount"):
        if check_mount_device(module, tgt):
            automount_file = tgt[: -len(".mount")] + ".automount"
            return (
                [basename, os.path.basename(automount_file)]
                if os.path.isfile(automount_file)
                else [basename]
            )
    return []


def render_unit(text, base_path, basename):
    # ponytail: naive sed-style rewrite instead of ini parsing; safe because ALL mnt-*
    # units rename uniformly. Upgrade path: real [Mount] section parsing if exotic units appear.
    if base_path != "/mnt":
        # (?<!/var) keeps existing /var/mnt/ paths from becoming /var/var/mnt/
        text = re.sub(r"(?<!/var)/mnt/", base_path.rstrip("/") + "/", text)
        # sibling unit refs must follow the rename: Requires=mnt-x.mount -> Requires=var-mnt-x.mount
        text = re.sub(r"\bmnt-([\w.-]+\.(?:mount|automount))\b", r"var-mnt-\1", text)
    m = re.search(r"^Where=(.+)$", text, re.M)
    if m:
        # .mount/.automount unit names must equal their canonical Where= path
        suffix = basename.rsplit(".", 1)[1]
        name = m.group(1).strip().strip("/").replace("/", "-") + "." + suffix
    else:
        # swaps have no Where=; nothing couples a swap unit's name to a path
        name = f"var-{basename}" if base_path != "/mnt" else basename
    return text, name


def manage_systemd_units(module, units, enable=True, start=True):
    """Enable/start units that are not already in the desired state."""
    changed = False
    for unit in units:
        if enable:
            rc, stdout, _ = run_systemctl(module, ["is-enabled", unit], check_rc=False)
            if rc != 0 or "enabled" not in stdout:
                if run_systemctl(module, ["enable", unit], check_rc=False)[0] != 0:
                    module.fail_json(msg=f"Failed to enable unit {unit}")
                changed = True

        if not start or unit.endswith(".mount"):
            # A .mount is either already mounted or pulled in by its automount on first
            # access; force-starting it here is wrong in both cases.
            continue

        if run_systemctl(module, ["is-active", unit], check_rc=False)[0] == 0:
            continue

        if run_systemctl(module, ["start", unit], check_rc=False)[0] != 0:
            module.fail_json(msg=f"Failed to start unit {unit}")
        changed = True
    return changed


def install_units(module, src_dir, basenames, dst, base_path, check_mode):
    """Render units via render_unit and install into dst; skips already-current content."""
    changed = False
    installed = []
    for basename in basenames:
        original_file = os.path.join(src_dir, basename)
        text, new_basename = render_unit(
            read_unit_text(module, original_file), base_path, basename
        )
        dest_path = os.path.join(dst, new_basename)
        installed.append(new_basename)

        if os.path.exists(dest_path) and read_unit_text(module, dest_path) == text:
            continue

        changed = True
        if not check_mode:
            tmp = os.path.join(dst, f".{new_basename}.tmp")
            try:
                with open(tmp, "w") as f_out:
                    f_out.write(text)
                os.chmod(tmp, 0o644)
                os.replace(tmp, dest_path)
            except OSError as e:
                with contextlib.suppress(OSError):
                    os.unlink(tmp)
                module.fail_json(msg=f"Failed to process {original_file}: {e}")
    return changed, installed


def remove_existing_mounts(module, src_dir, base_path):
    dst = module.params.get("dst", "/etc/systemd/system")
    changed = False

    # Only touch units this role's own source files would produce: render each source
    # file to its canonical dst name, then stop/disable + remove that file.
    for pattern in ["*.mount", "*.automount"]:
        for src in glob.glob(os.path.join(src_dir, pattern)):
            text, new_basename = render_unit(
                read_unit_text(module, src), base_path, os.path.basename(src)
            )
            unit_path = os.path.join(dst, new_basename)
            if not os.path.exists(unit_path):
                continue

            # process.yml re-installs right after this run, so a unit that already matches
            # its source is current, not stale: removing it would unmount a live device.
            if read_unit_text(module, unit_path) == text:
                continue

            try:
                if unit_exists(module, new_basename) and not module.check_mode:
                    if new_basename.endswith(".automount"):
                        run_systemctl(
                            module, ["disable", "--now", new_basename], check_rc=False
                        )
                    else:
                        run_systemctl(module, ["stop", new_basename], check_rc=False)
                        run_systemctl(module, ["disable", new_basename], check_rc=False)
                if not module.check_mode:
                    os.remove(unit_path)
                changed = True
            except Exception as e:
                module.fail_json(msg=f"Failed to remove unit {new_basename}: {e}")

    if changed and not module.check_mode:
        run_systemctl(module, ["daemon-reload"], check_rc=True)

    return changed


def process_single_mount(module):
    src_dir = module.params["src_dir"]
    dst = module.params["dst"]
    base_path = module.params["base_path"]
    mount_file = module.params["mount_file"]

    enabled_units = filter_mount_unit(module, os.path.join(src_dir, mount_file))
    if not enabled_units:
        module.exit_json(
            changed=False, msg=f"Mount file {mount_file} skipped: no device to mount"
        )
        return False

    changed, unit_files = install_units(
        module, src_dir, enabled_units, dst, base_path, module.check_mode
    )

    if unit_files and not module.check_mode:
        run_systemctl(module, ["daemon-reload"], check_rc=True)
        # The write is already a change; enable/start being a no-op must not erase it.
        changed = changed or manage_systemd_units(
            module, unit_files, enable=True, start=True
        )

    return module.exit_json(
        changed=changed,
        units_installed=unit_files,
        msg=f"Processed mount file {mount_file}",
    )


def main():
    module = AnsibleModule(
        argument_spec=dict(
            src_dir=dict(type="str", required=False),
            mount_file=dict(type="str", required=False),
            dst=dict(type="str", default="/etc/systemd/system"),
            base_path=dict(type="str", default="/mnt"),
            state=dict(type="str", default="present", choices=["present", "absent"]),
        ),
        supports_check_mode=True,
    )

    if module.params["state"] == "absent":
        if not module.params["src_dir"]:
            module.fail_json(msg="Parameter 'src_dir' is required for state 'absent'")
        return module.exit_json(
            changed=remove_existing_mounts(
                module, module.params["src_dir"], module.params["base_path"]
            )
        )

    if not module.params["mount_file"] or not module.params["src_dir"]:
        module.fail_json(msg="Parameters 'mount_file' and 'src_dir' are required")
    process_single_mount(module)


if __name__ == "__main__":
    main()
