"""Add or remove kernel boot parameters in a bootloader's configuration file.

Supports systemd-boot, rEFInd, GRUB and Limine. Each format keeps its kernel
command line in one place, described by a single entry in CMDLINE below; the
same description drives both editing and lookup.
"""

import os
import re
import shutil

from ansible.module_utils.basic import AnsibleModule

# Detection priority: the first existing path wins.
CONFIG_FILES = {
    "systemd-boot": "/boot/loader/entries/linux-cachyos.conf",
    "refind": "/boot/refind_linux.conf",
    "grub": "/etc/default/grub",
    "limine": "/etc/default/limine",
}

# Per format: (line regex whose group 2 holds the kernel parameters, the literal
# prefix of a command-line line to append when none exists, the quote that closes
# group 2). systemd-boot has no quotes; rEFInd has no line to invent.
CMDLINE = {
    "grub": (
        r'^(GRUB_CMDLINE_LINUX(?:_DEFAULT)?=")([^"]*)"',
        'GRUB_CMDLINE_LINUX_DEFAULT="',
        '"',
    ),
    "limine": (
        r'^(KERNEL_CMDLINE\[default\]\+?=")([^"]*)"',
        'KERNEL_CMDLINE[default]+="',
        '"',
    ),
    "systemd-boot": (r"^(options\s+)(.*)$", "options ", ""),
    "refind": (r'^(\s*"[^"]*"\s*")([^"]*)"', None, '"'),
}


def detect_bootloader():
    for name, path in CONFIG_FILES.items():
        if os.path.exists(path):
            return name
    return "none"


def config_path(bootloader_type, override=None):
    return override or CONFIG_FILES.get(bootloader_type)


def edit_params(params, add=None, remove=None):
    """Add/remove whole whitespace-separated parameters; returns (new, changed)."""
    tokens = params.split()
    if remove:
        drop = set(remove.split())
        tokens = [t for t in tokens if t not in drop]
    for token in add.split() if add else ():
        if token not in tokens:
            tokens.append(token)
    new = " ".join(tokens)
    return new, new != params


def _edit_first_entry(content, pattern, closing, add, remove):
    """rEFInd keeps kernel args on the first entry line; later entries are defaults."""
    lines = content.splitlines(keepends=True)
    out = []
    seen = False
    for line in lines:
        stripped = line.strip()
        if seen or not stripped or stripped.startswith("#"):
            out.append(line)
            continue
        seen = True
        match = re.match(pattern, line)
        if not match:
            out.append(line)
            continue
        params, changed = edit_params(match.group(2), add, remove)
        # Keep everything after the closing quote, including the line's newline.
        out.append(
            match.group(1) + params + closing + line[match.end() :] if changed else line
        )
    new_content = "".join(out)
    return new_content, new_content != content


def modify_config(content, bootloader_type, text_to_add=None, text_to_remove=None):
    """Edit `content` for `bootloader_type`; returns (new_content, changed)."""
    if not text_to_add and not text_to_remove:
        return content, False
    pattern, append_prefix, closing = CMDLINE[bootloader_type]

    if bootloader_type == "refind":
        return _edit_first_entry(content, pattern, closing, text_to_add, text_to_remove)

    def replace(match):
        params, changed = edit_params(match.group(2), text_to_add, text_to_remove)
        if not changed:
            return match.group(0)
        return match.group(1) + params + closing

    new_content = re.sub(pattern, replace, content, flags=re.MULTILINE)
    if text_to_add and append_prefix and not re.search(pattern, content, re.MULTILINE):
        new_content += f"\n{append_prefix}{text_to_add}{closing}\n"
        return new_content, True
    return new_content, new_content != content


def contains_args(content, bootloader_type, args):
    """True when every token of `args` appears in the bootloader's command line."""
    pattern, _, _ = CMDLINE[bootloader_type]
    tokens = {
        token
        for match in re.finditer(pattern, content, re.MULTILINE)
        for token in match.group(2).split()
    }
    return all(arg in tokens for arg in args.split())


def read_config(module, config_file):
    try:
        with open(config_file) as f:
            return f.read()
    except OSError as e:
        module.fail_json(msg=f"Failed to read config file: {e}")


def check_kernel_args_exist(module, bootloader_type, kernel_args, config_file=None):
    path = config_path(bootloader_type, config_file)
    if not path:
        module.fail_json(msg="Could not determine config file path")
    if not os.path.exists(path):
        module.fail_json(msg=f"Config file {path} does not exist")
    try:
        return contains_args(read_config(module, path), bootloader_type, kernel_args)
    except KeyError as e:
        module.fail_json(msg=f"Unsupported bootloader type: {e}")


def apply(
    module, bootloader_type, text_to_add=None, text_to_remove=None, config_file=None
):
    """Back up the config, then write the edited content. Returns (changed, msg)."""
    path = config_path(bootloader_type, config_file)
    if not path:
        module.fail_json(msg="Could not determine config file path")
    if not os.path.exists(path):
        module.fail_json(msg=f"Config file {path} does not exist")

    backup = path + ".bak"

    try:
        content = read_config(module, path)
        new_content, changed = modify_config(
            content, bootloader_type, text_to_add, text_to_remove
        )
    except KeyError as e:
        module.fail_json(msg=f"Unsupported bootloader type: {e}")

    if not changed:
        return False, "No changes needed to bootloader configuration"
    if module.check_mode:
        return True, "Would update bootloader configuration"

    # Only a real write needs a pristine backup; a no-op must not be blocked by a leftover .bak.
    if os.path.exists(backup):
        module.fail_json(
            msg=f"Backup file {backup} already exists. Please remove it to proceed."
        )
    try:
        shutil.copy2(path, backup)
        with open(path, "w") as f:
            f.write(new_content)
    except OSError as e:
        # The edit never landed; put the original file back.
        try:
            shutil.move(backup, path)
        except OSError:
            pass
        module.fail_json(msg=f"Failed to write config file: {e}")

    return True, f"Updated {bootloader_type} configuration at {path}"


def main():
    module = AnsibleModule(
        argument_spec=dict(
            text_to_add=dict(type="str", default=None),
            text_to_remove=dict(type="str", default=None),
            check_args=dict(type="str", default=None),
            bootloader=dict(
                type="str",
                choices=["auto", "systemd-boot", "refind", "grub", "limine"],
                default="auto",
            ),
            config_file=dict(type="str", default=None),
        ),
        supports_check_mode=True,
        required_one_of=[["text_to_add", "text_to_remove", "check_args"]],
    )

    bootloader_type = module.params["bootloader"]
    if bootloader_type == "auto":
        bootloader_type = detect_bootloader()
    config_file = module.params["config_file"]
    result = {
        "changed": False,
        "bootloader_type": bootloader_type,
        "config_file": config_path(bootloader_type, config_file),
    }

    if bootloader_type == "none":
        module.fail_json(
            msg="No supported bootloader detected (systemd-boot, refind, grub, or limine)"
        )

    if module.params["check_args"]:
        result["args_exist"] = check_kernel_args_exist(
            module, bootloader_type, module.params["check_args"], config_file
        )
        module.exit_json(**result)

    changed, message = apply(
        module,
        bootloader_type,
        module.params["text_to_add"],
        module.params["text_to_remove"],
        config_file,
    )
    result["changed"], result["msg"] = changed, message
    module.exit_json(**result)


if __name__ == "__main__":
    main()
