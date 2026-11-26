from ansible.module_utils.basic import AnsibleModule


def run_module() -> None:
    module = AnsibleModule(
        argument_spec=dict(
            packages=dict(type="list", required=True),
            scope=dict(type="str", default="user", choices=["user", "system"]),
            remove_extra=dict(type="bool", default=False),
            skip_packages=dict(type="list", default=[]),
        ),
        supports_check_mode=True,
    )

    packages = module.params["packages"]
    remove_extra = module.params["remove_extra"]
    skip_packages = module.params["skip_packages"]
    scope_flag = f"--{module.params['scope']}"

    rc, stdout, err = module.run_command(
        ["flatpak", "list", "--app", "--columns=application", scope_flag],
        check_rc=False,
    )
    if rc != 0:
        module.fail_json(msg=f"Failed to list installed Flatpak apps: {err}")
    installed = {line.strip() for line in stdout.splitlines() if line.strip()}

    to_add = [pkg for pkg in packages if pkg not in installed]
    extras = [pkg for pkg in installed if pkg not in packages]
    if remove_extra:
        to_remove = [pkg for pkg in extras if pkg not in skip_packages]
        to_skip = [pkg for pkg in extras if pkg in skip_packages]
    else:
        to_remove, to_skip = [], extras

    added, removed = [], []
    if module.check_mode:
        added, removed = to_add, to_remove
    else:
        for pkg in to_add:
            rc, _, err = module.run_command(
                ["flatpak", "install", scope_flag, "-y", pkg], check_rc=False
            )
            if rc != 0:
                module.fail_json(msg=f"Failed to install {pkg}: {err}")
            added.append(pkg)
        for pkg in to_remove:
            rc, _, err = module.run_command(
                ["flatpak", "uninstall", scope_flag, "-y", pkg], check_rc=False
            )
            if rc != 0:
                module.fail_json(msg=f"Failed to uninstall {pkg}: {err}")
            removed.append(pkg)

    parts = [
        f"{verb} {len(items)}"
        for verb, items in (
            ("added", added),
            ("removed", removed),
            ("kept", extras),
            ("skipped", to_skip),
        )
        if items
    ]
    message = (
        "Packages " + ", ".join(parts)
        if parts
        else "All packages are in the desired state"
    )
    module.exit_json(
        changed=bool(to_add or to_remove),
        added=added,
        removed=removed,
        kept=extras,
        skipped=to_skip,
        message=message,
    )


def main() -> None:
    run_module()


if __name__ == "__main__":
    main()
