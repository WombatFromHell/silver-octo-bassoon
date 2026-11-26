"""Behaviour tests for systemd_mount.

Real temp filesystem for unit files; only `module.run_command` is mocked, so the
argv systemd actually receives is part of the contract under test.
"""

import os
from unittest.mock import Mock

import pytest

from systemd_mount import (
    check_mount_device,
    filter_mount_unit,
    install_units,
    manage_systemd_units,
    process_single_mount,
    remove_existing_mounts,
    render_unit,
    run_systemctl,
    unit_exists,
)


def systemctl(active=(), events=None, fail_on=()):
    """Fake systemctl: `active` lists loaded units; `fail_on` fails those commands."""

    def run(args, **kwargs):
        if events is not None:
            events.append(list(args))
        command, name = args[1], args[-1]
        if command in fail_on:
            return (1, "", f"{command} failed")
        if command == "list-units":
            return (
                0,
                f"{name} loaded active mounted {name}\n" if name in active else "",
                "",
            )
        if command == "is-enabled":
            return (0, "enabled\n", "") if name in active else (1, "not-enabled\n", "")
        if command == "is-active":
            return (0, "active\n", "") if name in active else (1, "inactive\n", "")
        return (0, "", "")

    return run


def unit_src(where, what="/dev/sda1"):
    return f"[Unit]\nDescription=test\n\n[Mount]\nWhat={what}\nWhere={where}\nOptions=noatime\n"


@pytest.fixture
def dirs(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    return src, dst


class TestUnitExists:
    def test_loaded_unit_is_found(self, mock_ansible_module):
        mock_ansible_module.run_command = Mock(
            return_value=(
                0,
                "mnt-data0.mount    loaded active mounted /mnt/data0\n",
                "",
            )
        )
        assert unit_exists(mock_ansible_module, "mnt-data0.mount") is True

    def test_flags_are_their_own_arguments_not_smuggled_into_the_unit_name(
        self, mock_ansible_module
    ):
        mock_ansible_module.run_command = Mock(return_value=(0, "", ""))
        unit_exists(mock_ansible_module, "mnt-data0.mount")
        assert mock_ansible_module.run_command.call_args.args[0] == [
            "systemctl",
            "list-units",
            "--all",
            "--no-legend",
            "--no-pager",
            "mnt-data0.mount",
        ]

    def test_missing_unit_is_not_found(self, mock_ansible_module):
        mock_ansible_module.run_command = Mock(return_value=(0, "", ""))
        assert unit_exists(mock_ansible_module, "mnt-data0.mount") is False

    def test_similar_unit_name_is_not_a_hit(self, mock_ansible_module):
        mock_ansible_module.run_command = Mock(
            return_value=(0, "mnt-data0-extra.mount loaded active mounted /mnt/x\n", "")
        )
        assert unit_exists(mock_ansible_module, "mnt-data0.mount") is False

    def test_failed_query_is_not_found(self, mock_ansible_module):
        mock_ansible_module.run_command = Mock(return_value=(1, "", "boom"))
        assert unit_exists(mock_ansible_module, "mnt-data0.mount") is False


class TestRunSystemctl:
    def test_every_argument_is_passed_separately(self, mock_ansible_module):
        run_systemctl(mock_ansible_module, ["disable", "--now", "mnt-x.automount"])
        assert mock_ansible_module.run_command.call_args.args[0] == [
            "systemctl",
            "disable",
            "--now",
            "mnt-x.automount",
        ]

    def test_returns_rc_stdout_stderr(self, mock_ansible_module):
        mock_ansible_module.run_command = Mock(return_value=(3, "out", "err"))
        assert run_systemctl(
            mock_ansible_module, ["is-enabled", "x.mount"], check_rc=False
        ) == (
            3,
            "out",
            "err",
        )


class TestCheckMountDevice:
    def test_readable_device_is_valid(self, dirs, mock_ansible_module):
        src, _ = dirs
        device = src / "device"
        device.write_text("x")
        mount = src / "mnt-data0.mount"
        mount.write_text(unit_src("/mnt/data0", str(device)))
        assert check_mount_device(mock_ansible_module, str(mount)) is True

    def test_network_mount_is_valid_without_a_local_device(
        self, dirs, mock_ansible_module
    ):
        src, _ = dirs
        mount = src / "mnt-nas.mount"
        mount.write_text(unit_src("/mnt/nas", "//nas/share"))
        assert check_mount_device(mock_ansible_module, str(mount)) is True

    def test_unavailable_device_is_invalid(self, dirs, mock_ansible_module):
        src, _ = dirs
        mount = src / "mnt-data0.mount"
        mount.write_text(unit_src("/mnt/data0", str(src / "gone")))
        assert check_mount_device(mock_ansible_module, str(mount)) is False

    def test_missing_what_line_fails_the_module(self, dirs, mock_ansible_module):
        src, _ = dirs
        mount = src / "mnt-data0.mount"
        mount.write_text("[Mount]\nWhere=/mnt/data0\n")
        with pytest.raises(SystemExit):
            check_mount_device(mock_ansible_module, str(mount))
        assert (
            "Could not find 'What='"
            in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )

    def test_missing_file_fails_the_module(self, dirs, mock_ansible_module):
        src, _ = dirs
        with pytest.raises(SystemExit):
            check_mount_device(mock_ansible_module, str(src / "absent.mount"))
        assert (
            "does not exist or is unreadable"
            in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )


class TestFilterMountUnit:
    def test_automount_pair_is_returned_when_the_device_exists(self, dirs, mocker):
        src, _ = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))
        (src / "mnt-data0.automount").write_text("[Automount]\nWhere=/mnt/data0\n")
        module = mocker.Mock()
        assert filter_mount_unit(module, str(src / "mnt-data0.automount")) == [
            "mnt-data0.automount",
            "mnt-data0.mount",
        ]

    def test_mount_with_no_automount_returns_only_the_mount(
        self, dirs, mock_ansible_module
    ):
        src, _ = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))
        assert filter_mount_unit(mock_ansible_module, str(src / "mnt-data0.mount")) == [
            "mnt-data0.mount"
        ]

    def test_unavailable_device_filters_everything_out(self, dirs, mock_ansible_module):
        src, _ = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(src / "gone")))
        assert (
            filter_mount_unit(mock_ansible_module, str(src / "mnt-data0.mount")) == []
        )

    def test_unrelated_file_filters_everything_out(self, dirs, mock_ansible_module):
        src, _ = dirs
        (src / "README.md").write_text("hi")
        assert filter_mount_unit(mock_ansible_module, str(src / "README.md")) == []


class TestRenderUnit:
    def test_mnt_passthrough_keeps_names_and_paths(self):
        text, name = render_unit(unit_src("/mnt/data0"), "/mnt", "mnt-data0.mount")
        assert name == "mnt-data0.mount"
        assert "Where=/mnt/data0" in text

    def test_base_path_rewrite_renames_the_unit_and_its_sibling_refs(self):
        text, name = render_unit(unit_src("/mnt/data0"), "/var/mnt", "mnt-data0.mount")
        assert name == "var-mnt-data0.mount"
        assert "Where=/var/mnt/data0" in text

    def test_sibling_unit_references_follow_the_rename(self):
        source = (
            "[Unit]\nRequires=mnt-data0.automount\nAfter=mnt-data0.automount\n\n"
            + unit_src("/mnt/data0")
        )
        text, _ = render_unit(source, "/var/mnt", "mnt-data0.mount")
        assert "Requires=var-mnt-data0.automount" in text
        assert "After=var-mnt-data0.automount" in text

    def test_existing_var_mnt_paths_are_not_double_rewritten(self):
        text, name = render_unit(
            unit_src("/var/mnt/data0"), "/var/mnt", "var-mnt-data0.mount"
        )
        assert "Where=/var/mnt/data0" in text
        assert "/var/var/" not in text
        assert name == "var-mnt-data0.mount"

    def test_automount_keeps_its_suffix(self):
        text, name = render_unit(
            "[Automount]\nWhere=/mnt/data0\n", "/var/mnt", "mnt-data0.automount"
        )
        assert name == "var-mnt-data0.automount"
        assert "Where=/var/mnt/data0" in text

    def test_swap_unit_has_no_where_and_keeps_a_prefixed_name(self):
        text, name = render_unit(
            "[Swap]\nWhat=/dev/sda3\n", "/var/mnt", "swap-sda3.swap"
        )
        assert name == "var-swap-sda3.swap"
        assert "What=/dev/sda3" in text


class TestInstallUnits:
    def test_new_unit_is_written_with_readable_permissions(
        self, dirs, mock_ansible_module
    ):
        src, dst = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))

        changed, installed = install_units(
            mock_ansible_module,
            str(src),
            ["mnt-data0.mount"],
            str(dst),
            "/var/mnt",
            False,
        )

        assert changed is True
        assert installed == ["var-mnt-data0.mount"]
        written = dst / "var-mnt-data0.mount"
        assert written.read_text().startswith("[Unit]")
        assert "Where=/var/mnt/data0" in written.read_text()
        assert written.stat().st_mode & 0o777 == 0o644

    def test_identical_content_is_left_alone(self, dirs, mock_ansible_module):
        src, dst = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))
        (dst / "var-mnt-data0.mount").write_text(
            render_unit(
                unit_src("/mnt/data0", str(device)), "/var/mnt", "mnt-data0.mount"
            )[0]
        )

        changed, installed = install_units(
            mock_ansible_module,
            str(src),
            ["mnt-data0.mount"],
            str(dst),
            "/var/mnt",
            False,
        )

        assert changed is False
        assert installed == ["var-mnt-data0.mount"]

    def test_check_mode_reports_change_without_writing(self, dirs, mock_ansible_module):
        src, dst = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))

        changed, _ = install_units(
            mock_ansible_module,
            str(src),
            ["mnt-data0.mount"],
            str(dst),
            "/var/mnt",
            True,
        )

        assert changed is True
        assert list(dst.iterdir()) == []

    def test_an_unreadable_source_fails_the_module(
        self, dirs, mock_ansible_module, mocker
    ):
        """A source unit we cannot read must fail the module, not raise a traceback."""
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0"))
        mocker.patch("systemd_mount.open", side_effect=OSError("permission denied"))

        with pytest.raises(SystemExit):
            install_units(
                mock_ansible_module,
                str(src),
                ["mnt-data0.mount"],
                str(dst),
                "/var/mnt",
                False,
            )
        assert "Failed to read" in mock_ansible_module.fail_json.call_args.kwargs["msg"]

    def test_a_failed_rename_leaves_the_existing_unit_and_no_temp_file(
        self, dirs, mock_ansible_module, mocker
    ):
        """Install must be atomic: a failed rename leaves the old unit untouched."""
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0"))
        (dst / "var-mnt-data0.mount").write_text("[Mount]\nWhere=/old\n")
        mocker.patch("systemd_mount.os.replace", side_effect=OSError("rename failed"))

        with pytest.raises(SystemExit):
            install_units(
                mock_ansible_module,
                str(src),
                ["mnt-data0.mount"],
                str(dst),
                "/var/mnt",
                False,
            )
        assert (
            "Failed to process" in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )
        assert (dst / "var-mnt-data0.mount").read_text() == "[Mount]\nWhere=/old\n"
        assert [p for p in dst.iterdir() if p.name.endswith(".tmp")] == []


class TestRemoveExistingMounts:
    def _seed(self, dirs):
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0"))
        (src / "mnt-Downloads.automount").write_text(
            "[Automount]\nWhere=/mnt/Downloads\n"
        )
        for name in (
            "var-mnt-data0.mount",
            "var-mnt-Downloads.automount",
            "not-ours.mount",
        ):
            (dst / name).write_text("[Mount]\nWhere=/x\n")
        return src, dst

    def test_active_unit_is_stopped_before_its_file_is_removed(
        self, dirs, mock_ansible_module, mocker
    ):
        src, dst = self._seed(dirs)
        events = []
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(
                ["var-mnt-data0.mount", "var-mnt-Downloads.automount"], events=events
            )
        )

        def remove(path):
            events.append(f"rm:{os.path.basename(path)}")
            os.unlink(path)

        mocker.patch("systemd_mount.os.remove", side_effect=remove)

        assert remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt") is True
        assert not (dst / "var-mnt-data0.mount").exists()
        assert not (dst / "var-mnt-Downloads.automount").exists()
        assert (dst / "not-ours.mount").exists(), "must only touch units this role owns"

        assert ["systemctl", "stop", "var-mnt-data0.mount"] in events
        assert [
            "systemctl",
            "disable",
            "--now",
            "var-mnt-Downloads.automount",
        ] in events
        assert events.index(
            ["systemctl", "stop", "var-mnt-data0.mount"]
        ) < events.index("rm:var-mnt-data0.mount")

    def test_inactive_unit_is_removed_without_touching_systemd(
        self, dirs, mock_ansible_module, mocker
    ):
        src, dst = self._seed(dirs)
        events = []
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl([], events=events)
        )
        mocker.patch("systemd_mount.os.remove", side_effect=os.remove)

        assert remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt") is True
        assert not (dst / "var-mnt-data0.mount").exists()
        assert ["systemctl", "stop", "var-mnt-data0.mount"] not in events

    def test_check_mode_leaves_files_in_place(self, dirs, mock_ansible_module, mocker):
        src, dst = self._seed(dirs)
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.check_mode = True
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(["var-mnt-data0.mount"])
        )

        assert remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt") is True
        assert (dst / "var-mnt-data0.mount").exists()

    def test_a_current_unit_is_left_in_place(self, dirs, mock_ansible_module, mocker):
        """process.yml re-installs right after this; rewriting a live unit would unmount it."""
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0"))
        text, name = render_unit(unit_src("/mnt/data0"), "/var/mnt", "mnt-data0.mount")
        (dst / name).write_text(text)
        events = []
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl([name], events=events)
        )

        assert (
            remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt") is False
        )
        assert (dst / name).exists()
        assert events == []

    def test_daemon_reload_runs_once_when_units_changed(
        self, dirs, mock_ansible_module, mocker
    ):
        src, dst = self._seed(dirs)
        events = []
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl([], events=events)
        )
        mocker.patch("systemd_mount.os.remove", side_effect=os.remove)

        remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt")
        assert events.count(["systemctl", "daemon-reload"]) == 1

    def test_removal_failure_fails_the_module(self, dirs, mock_ansible_module, mocker):
        src, dst = self._seed(dirs)
        mock_ansible_module.params = {"dst": str(dst)}
        mock_ansible_module.run_command = mocker.Mock(side_effect=systemctl([]))
        mocker.patch(
            "systemd_mount.os.remove", side_effect=OSError("permission denied")
        )

        with pytest.raises(SystemExit):
            remove_existing_mounts(mock_ansible_module, str(src), "/var/mnt")
        assert (
            "permission denied" in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )


class TestManageSystemdUnits:
    def test_enabled_and_active_unit_is_left_alone(self, mock_ansible_module, mocker):
        events = []
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(["svc.service"], events=events)
        )
        assert manage_systemd_units(mock_ansible_module, ["svc.service"]) is False
        assert events == [
            ["systemctl", "is-enabled", "svc.service"],
            ["systemctl", "is-active", "svc.service"],
        ]

    def test_inactive_unit_is_enabled_and_started(self, mock_ansible_module, mocker):
        events = []
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(events=events)
        )
        assert manage_systemd_units(mock_ansible_module, ["svc.service"]) is True
        assert events == [
            ["systemctl", "is-enabled", "svc.service"],
            ["systemctl", "enable", "svc.service"],
            ["systemctl", "is-active", "svc.service"],
            ["systemctl", "start", "svc.service"],
        ]

    def test_a_failed_enable_fails_the_module(self, mock_ansible_module, mocker):
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(fail_on=["enable"])
        )
        with pytest.raises(SystemExit):
            manage_systemd_units(mock_ansible_module, ["svc.service"])
        assert (
            "Failed to enable" in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )

    def test_a_failed_start_fails_the_module(self, mock_ansible_module, mocker):
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(fail_on=["start"])
        )
        with pytest.raises(SystemExit):
            manage_systemd_units(mock_ansible_module, ["mnt-x.automount"], enable=False)
        assert (
            "Failed to start" in mock_ansible_module.fail_json.call_args.kwargs["msg"]
        )

    def test_automount_is_started_without_touching_its_mount(
        self, mock_ansible_module, mocker
    ):
        events = []
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(events=events)
        )
        assert (
            manage_systemd_units(mock_ansible_module, ["mnt-x.automount"], enable=False)
            is True
        )
        assert events == [
            ["systemctl", "is-active", "mnt-x.automount"],
            ["systemctl", "start", "mnt-x.automount"],
        ]

    def test_mount_unit_is_never_force_started(self, mock_ansible_module, mocker):
        """A .mount is either already mounted or pulled in by its automount on access."""
        events = []
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(events=events)
        )
        assert (
            manage_systemd_units(mock_ansible_module, ["mnt-x.mount"], enable=False)
            is False
        )
        assert events == []


class TestProcessSingleMount:
    def test_unvalidated_mount_file_exits_without_installing(
        self, dirs, mock_ansible_module
    ):
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(src / "gone")))
        mock_ansible_module.params = {
            "src_dir": str(src),
            "dst": str(dst),
            "base_path": "/var/mnt",
            "mount_file": "mnt-data0.mount",
        }

        process_single_mount(mock_ansible_module)

        mock_ansible_module.exit_json.assert_called_once()
        assert "skipped" in mock_ansible_module.exit_json.call_args.kwargs["msg"]
        assert list(dst.iterdir()) == []

    def test_valid_mount_is_installed_and_reloaded(
        self, dirs, mock_ansible_module, mocker
    ):
        src, dst = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))
        mock_ansible_module.params = {
            "src_dir": str(src),
            "dst": str(dst),
            "base_path": "/var/mnt",
            "mount_file": "mnt-data0.mount",
        }
        mock_ansible_module.run_command = mocker.Mock(side_effect=systemctl())

        process_single_mount(mock_ansible_module)

        assert (dst / "var-mnt-data0.mount").exists()
        assert mock_ansible_module.exit_json.call_args.kwargs["units_installed"] == [
            "var-mnt-data0.mount"
        ]
        assert ["systemctl", "daemon-reload"] in [
            c.args[0] for c in mock_ansible_module.run_command.call_args_list
        ]

    def test_installing_an_already_enabled_unit_still_reports_the_write(
        self, dirs, mock_ansible_module, mocker
    ):
        """The file write is the change; enable/start being a no-op must not erase it."""
        src, dst = dirs
        device = src / "device"
        device.write_text("x")
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0", str(device)))
        mock_ansible_module.params = {
            "src_dir": str(src),
            "dst": str(dst),
            "base_path": "/var/mnt",
            "mount_file": "mnt-data0.mount",
        }
        mock_ansible_module.run_command = mocker.Mock(
            side_effect=systemctl(active=["var-mnt-data0.mount"])
        )

        process_single_mount(mock_ansible_module)

        assert (dst / "var-mnt-data0.mount").exists()
        assert mock_ansible_module.exit_json.call_args.kwargs["changed"] is True


class TestMain:
    def _module(self, mocker, params):
        module = mocker.Mock()
        module.params = params
        module.check_mode = False
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        module.exit_json = mocker.Mock()
        module.run_command = mocker.Mock(return_value=(0, "", ""))
        mocker.patch("systemd_mount.AnsibleModule", return_value=module)
        return module

    def test_absent_requires_src_dir(self, mocker):
        module = self._module(
            mocker, {"state": "absent", "src_dir": None, "mode": "single_mount"}
        )
        from systemd_mount import main

        with pytest.raises(SystemExit):
            main()
        assert "src_dir" in module.fail_json.call_args.kwargs["msg"]

    def test_single_mount_requires_mount_file(self, mocker):
        module = self._module(
            mocker,
            {
                "state": "present",
                "src_dir": "/x",
                "mount_file": None,
                "mode": "single_mount",
            },
        )
        from systemd_mount import main

        with pytest.raises(SystemExit):
            main()
        assert "mount_file" in module.fail_json.call_args.kwargs["msg"]

    def test_absent_removes_units_and_reports_change(self, mocker, dirs):
        src, dst = dirs
        (src / "mnt-data0.mount").write_text(unit_src("/mnt/data0"))
        (dst / "var-mnt-data0.mount").write_text("[Mount]\nWhere=/x\n")
        module = self._module(
            mocker,
            {
                "state": "absent",
                "src_dir": str(src),
                "dst": str(dst),
                "base_path": "/var/mnt",
                "mode": "single_mount",
            },
        )
        module.run_command = mocker.Mock(side_effect=systemctl())

        from systemd_mount import main

        main()

        assert module.exit_json.call_args.kwargs["changed"] is True
        assert not (dst / "var-mnt-data0.mount").exists()
