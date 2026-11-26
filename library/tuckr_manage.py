import json
import os
import shutil
import time
from typing import Any, Dict, List, Tuple

from ansible.module_utils.basic import AnsibleModule

# tuckr is installed into /usr/local/bin, which is not always on PATH.
ENV = {"PATH": "/usr/local/bin:" + os.environ.get("PATH", "")}


class TuckrManager:
    def __init__(self, module: AnsibleModule):
        self.module = module
        self.result: Dict[str, Any] = {"changed": False}
        self.check_mode = module.check_mode
        self._moved: List[Tuple[str, str]] = []

    def is_tuckr_available(self) -> bool:
        rc, _, err = self.module.run_command(["tuckr", "--version"], environ_update=ENV)
        if rc != 0:
            self.module.fail_json(
                msg="tuckr not found in PATH or not executable", stderr=err
            )
        return True

    def status(self, name: str) -> Dict[str, Any]:
        """tuckr's own registry state for one group (read-only, so check mode safe)."""
        rc, out, _ = self.module.run_command(
            ["tuckr", "status", "--json", name], environ_update=ENV
        )
        if rc != 0 or not out:
            return {}
        try:
            return json.loads(out)
        except ValueError:
            return {}

    def _restore(self) -> None:
        """tuckr never took these files over, so put them back where the user left them."""
        for path, backup_path in self._moved:
            try:
                shutil.move(backup_path, path)
            except OSError as e:
                self.module.fail_json(
                    msg=f"Could not restore {path} from backup {backup_path}: {e}"
                )
        self._moved = []

    def backup_files(self, paths: List[str]) -> bool:
        """Move conflicting targets aside so --force cannot destroy user data."""
        if not paths:
            return True
        backup_dir = os.path.expanduser("~/.tuckr_backups")
        timestamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            os.makedirs(backup_dir, exist_ok=True)
            for path in paths:
                if not os.path.exists(path):
                    continue
                backup_path = os.path.join(
                    backup_dir, f"{os.path.basename(path)}.{timestamp}"
                )
                shutil.move(path, backup_path)
                self._moved.append((path, backup_path))
                self.module.warn(f"Backed up {path} to {backup_path}")
            return True
        except Exception as e:
            self.module.warn(f"Backup failed: {e}")
            self._restore()
            return False

    def handle_add(self, name: str, force: bool, backup: bool) -> bool:
        if not os.path.exists(os.path.expanduser("~/.config/dotfiles")):
            self.result["msg"] = f"Dotfiles root not found, skipping '{name}'"
            return True

        state = self.status(name)
        if name in state.get("symlinked", []) and name not in state.get(
            "not_symlinked", []
        ):
            self.result["msg"] = f"Config for '{name}' already symlinked"
            return True

        conflicts = [c["target_path"] for c in state.get("conflicts", {}).get(name, [])]
        if conflicts:
            self.result["conflicts"] = conflicts

        if self.check_mode:
            self.result["changed"] = True
            self.result["msg"] = f"Would add tuckr config for '{name}'"
            return True

        add_cmd = (
            ["tuckr", "add", "--force", "-y", name]
            if force
            else ["tuckr", "add", "-y", name]
        )
        if force and backup and not self.backup_files(conflicts):
            self.result["msg"] = (
                f"Refusing to force-add '{name}': backup of conflicting files failed"
            )
            return False
        rc, out, err = self.module.run_command(add_cmd, environ_update=ENV)
        if rc != 0:
            self._restore()
            self.result["msg"] = err.strip() or out.strip() or "Unknown error"
            return False

        self.result["changed"] = True
        self.result["msg"] = f"Successfully added tuckr config for '{name}'"
        return True

    def execute(self, name: str, force: bool, backup: bool) -> Dict[str, Any]:
        """A failed backup or a failed add fails the module; `conflicts` lists what was moved aside."""
        self.is_tuckr_available()
        if not self.handle_add(name, force, backup):
            self.module.fail_json(**self.result)
        return self.result


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "name": {"type": "str", "required": True},
            "force": {"type": "bool", "default": False},
            "backup": {"type": "bool", "default": True},
        },
        supports_check_mode=True,
    )
    module.exit_json(
        **TuckrManager(module).execute(
            name=module.params["name"],
            force=module.params["force"],
            backup=module.params["backup"],
        )
    )


if __name__ == "__main__":
    main()
