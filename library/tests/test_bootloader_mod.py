"""Behaviour tests for bootloader_mod.

Every test drives a real config file through the public entry points, so the
contract pinned here is "what ends up in the bootloader's config", not which
private helper ran.
"""

import pytest

import bootloader_mod

GRUB = 'GRUB_CMDLINE_LINUX_DEFAULT="rhgb quiet"\nGRUB_CMDLINE_LINUX="root=/dev/sda1"\n'
GRUB_ALL = 'GRUB_CMDLINE_LINUX_DEFAULT="rhgb quiet"\nGRUB_CMDLINE_LINUX="quiet"\n'
LIMINE = 'KERNEL_CMDLINE[default]+="rhgb quiet"\n'
ENTRY = (
    "title Bazzite\n"
    "options rhgb root=UUID=abc quiet rootflags=subvol\n"
    "linux /boot/vmlinuz\n"
    "initrd /boot/initrd.img\n"
)
REFIND = (
    '"Default Linux" "root=UUID=abc rw quiet"\n"Fallback" "root=UUID=abc rw quiet"\n'
)


def exists(*paths):
    return lambda path: path in paths


class TestDetection:
    def test_priority_order(self, mocker):
        mocker.patch(
            "bootloader_mod.os.path.exists", side_effect=exists("/etc/default/grub")
        )
        assert bootloader_mod.detect_bootloader() == "grub"

    def test_systemd_boot_beats_grub(self, mocker):
        mocker.patch(
            "bootloader_mod.os.path.exists",
            side_effect=exists(
                "/boot/loader/entries/linux-cachyos.conf", "/etc/default/grub"
            ),
        )
        assert bootloader_mod.detect_bootloader() == "systemd-boot"

    def test_nothing_found(self, mocker):
        mocker.patch("bootloader_mod.os.path.exists", side_effect=exists())
        assert bootloader_mod.detect_bootloader() == "none"

    def test_explicit_config_file_wins(self):
        assert bootloader_mod.config_path("grub", "/srv/grub") == "/srv/grub"

    def test_default_path_per_type(self):
        assert bootloader_mod.config_path("refind") == "/boot/refind_linux.conf"
        assert bootloader_mod.config_path("limine") == "/etc/default/limine"

    def test_unknown_type_has_no_path(self):
        assert bootloader_mod.config_path("qboot") is None


class TestGrub:
    def test_add_reaches_every_command_line_assignment(self):
        content, changed = bootloader_mod.modify_config(
            GRUB, "grub", text_to_add="nosmt"
        )
        assert changed is True
        assert content == (
            'GRUB_CMDLINE_LINUX_DEFAULT="rhgb quiet nosmt"\n'
            'GRUB_CMDLINE_LINUX="root=/dev/sda1 nosmt"\n'
        )

    def test_add_is_idempotent(self):
        content, changed = bootloader_mod.modify_config(
            GRUB_ALL, "grub", text_to_add="quiet"
        )
        assert changed is False
        assert content == GRUB_ALL

    def test_remove_drops_the_whole_token(self):
        content, changed = bootloader_mod.modify_config(
            GRUB, "grub", text_to_remove="quiet"
        )
        assert changed is True
        assert content == (
            'GRUB_CMDLINE_LINUX_DEFAULT="rhgb"\nGRUB_CMDLINE_LINUX="root=/dev/sda1"\n'
        )

    def test_remove_leaves_similar_tokens_alone(self):
        content, changed = bootloader_mod.modify_config(
            'GRUB_CMDLINE_LINUX_DEFAULT="quietly quiet"\n',
            "grub",
            text_to_remove="quiet",
        )
        assert changed is True
        assert content == 'GRUB_CMDLINE_LINUX_DEFAULT="quietly"\n'

    def test_appends_an_assignment_when_none_exists(self):
        content, changed = bootloader_mod.modify_config(
            "# empty\n", "grub", text_to_add="nosmt"
        )
        assert changed is True
        assert content == '# empty\n\nGRUB_CMDLINE_LINUX_DEFAULT="nosmt"\n'

    def test_nothing_to_add_or_remove_changes_nothing(self):
        content, changed = bootloader_mod.modify_config(GRUB, "grub")
        assert changed is False
        assert content == GRUB


class TestLimine:
    def test_add_and_remove(self):
        content, changed = bootloader_mod.modify_config(
            LIMINE, "limine", text_to_add="nosmt"
        )
        assert changed is True
        assert content == 'KERNEL_CMDLINE[default]+="rhgb quiet nosmt"\n'
        content, changed = bootloader_mod.modify_config(
            content, "limine", text_to_remove="nosmt"
        )
        assert changed is True
        assert content == LIMINE

    def test_appends_when_no_assignment_exists(self):
        content, changed = bootloader_mod.modify_config(
            "[default]\n", "limine", text_to_add="nosmt"
        )
        assert changed is True
        assert content == '[default]\n\nKERNEL_CMDLINE[default]+="nosmt"\n'


class TestSystemdBoot:
    def test_add_lands_on_the_options_line(self):
        """systemd-boot ignores a bare line, so args must join `options`."""
        content, changed = bootloader_mod.modify_config(
            ENTRY, "systemd-boot", text_to_add="nosmt"
        )
        assert changed is True
        assert content.splitlines() == [
            "title Bazzite",
            "options rhgb root=UUID=abc quiet rootflags=subvol nosmt",
            "linux /boot/vmlinuz",
            "initrd /boot/initrd.img",
        ]

    def test_add_is_idempotent(self):
        _, changed = bootloader_mod.modify_config(
            ENTRY, "systemd-boot", text_to_add="quiet"
        )
        assert changed is False

    def test_remove_from_options_line(self):
        content, changed = bootloader_mod.modify_config(
            ENTRY, "systemd-boot", text_to_remove="rootflags=subvol"
        )
        assert changed is True
        assert content.splitlines()[1] == "options rhgb root=UUID=abc quiet"
        assert "rootflags" not in content

    def test_appends_an_options_line_when_absent(self):
        content, changed = bootloader_mod.modify_config(
            "title Bazzite\nlinux /boot/vmlinuz\n", "systemd-boot", text_to_add="nosmt"
        )
        assert changed is True
        assert content == "title Bazzite\nlinux /boot/vmlinuz\n\noptions nosmt\n"

    def test_a_multi_word_add_is_added_once(self):
        """Roles pass several kernel args at once; a second run must not duplicate them."""
        args = "kvm.ignore_msrs=1 amd_iommu=on"
        content, changed = bootloader_mod.modify_config(
            ENTRY, "systemd-boot", text_to_add=args
        )
        assert changed is True
        assert content.splitlines()[1] == (
            "options rhgb root=UUID=abc quiet rootflags=subvol " + args
        )
        _, changed = bootloader_mod.modify_config(
            content, "systemd-boot", text_to_add=args
        )
        assert changed is False


class TestRefind:
    def test_only_the_first_entry_line_is_edited(self):
        content, changed = bootloader_mod.modify_config(
            REFIND, "refind", text_to_add="nosmt"
        )
        assert changed is True
        assert content == (
            '"Default Linux" "root=UUID=abc rw quiet nosmt"\n'
            '"Fallback" "root=UUID=abc rw quiet"\n'
        )

    def test_removed_line_keeps_its_newline(self):
        """Dropping the newline would glue the entries into one line."""
        content, changed = bootloader_mod.modify_config(
            REFIND, "refind", text_to_remove="quiet"
        )
        assert changed is True
        assert content.splitlines() == [
            '"Default Linux" "root=UUID=abc rw"',
            '"Fallback" "root=UUID=abc rw quiet"',
        ]

    def test_add_to_an_entry_with_no_params(self):
        content, changed = bootloader_mod.modify_config(
            '"Default Linux" ""\n', "refind", text_to_add="quiet"
        )
        assert changed is True
        assert content == '"Default Linux" "quiet"\n'

    def test_comments_and_blank_lines_are_not_entries(self):
        content, changed = bootloader_mod.modify_config(
            '# a comment\n\n"Default Linux" "rw quiet"\n', "refind", text_to_add="nosmt"
        )
        assert changed is True
        assert content == '# a comment\n\n"Default Linux" "rw quiet nosmt"\n'

    def test_no_edit_when_the_arg_is_already_there(self):
        _, changed = bootloader_mod.modify_config(REFIND, "refind", text_to_add="quiet")
        assert changed is False

    def test_a_first_line_without_quoted_params_is_left_alone(self):
        content = 'boot "linux" extra\n'
        _, changed = bootloader_mod.modify_config(
            content, "refind", text_to_add="quiet"
        )
        assert changed is False
        assert content == 'boot "linux" extra\n'


class TestCheckArgs:
    @pytest.mark.parametrize(
        "content, bootloader, args, found",
        [
            (GRUB, "grub", "quiet", True),
            (GRUB, "grub", "nosmt", False),
            (GRUB, "grub", "qui", False),
            (ENTRY, "systemd-boot", "rootflags=subvol", True),
            (ENTRY, "systemd-boot", "rootflags", False),
            (LIMINE, "limine", "rhgb quiet", True),
            (LIMINE, "limine", "rhgb nosmt", False),
            (REFIND, "refind", "rw quiet", True),
            (REFIND, "refind", "nosmt", False),
        ],
    )
    def test_token_exact_presence(self, content, bootloader, args, found):
        assert bootloader_mod.contains_args(content, bootloader, args) is found

    def test_missing_file_fails_the_module(self, tmp_path, mocker):
        module = mocker.Mock()
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        with pytest.raises(SystemExit):
            bootloader_mod.check_kernel_args_exist(
                module, "grub", "quiet", str(tmp_path / "gone")
            )

    def test_unsupported_bootloader_fails_the_module(self, tmp_path, mocker):
        config = tmp_path / "conf"
        config.write_text(GRUB)
        module = mocker.Mock()
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        with pytest.raises(SystemExit):
            bootloader_mod.check_kernel_args_exist(
                module, "qboot", "quiet", str(config)
            )
        assert "Unsupported bootloader" in module.fail_json.call_args.kwargs["msg"]

    def test_unknown_type_with_no_config_file_fails_the_module(self, mocker):
        module = mocker.Mock()
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        with pytest.raises(SystemExit):
            bootloader_mod.check_kernel_args_exist(module, "qboot", "quiet")
        assert (
            "Could not determine config file path"
            in module.fail_json.call_args.kwargs["msg"]
        )


class TestApplyToDisk:
    def _module(self, mocker):
        module = mocker.Mock()
        module.check_mode = False
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        return module

    def test_backup_then_write(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        changed, msg = bootloader_mod.apply(
            self._module(mocker), "grub", text_to_add="nosmt", config_file=str(config)
        )
        assert changed is True
        assert "nosmt" in config.read_text()
        assert (tmp_path / "grub.bak").read_text() == GRUB
        assert "grub" in msg

    def test_no_change_leaves_the_file_and_no_backup(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB_ALL)
        changed, msg = bootloader_mod.apply(
            self._module(mocker), "grub", text_to_add="quiet", config_file=str(config)
        )
        assert changed is False
        assert config.read_text() == GRUB_ALL
        assert not (tmp_path / "grub.bak").exists()
        assert "No changes" in msg

    def test_check_mode_writes_nothing(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        module = self._module(mocker)
        module.check_mode = True
        changed, msg = bootloader_mod.apply(
            module, "grub", text_to_add="nosmt", config_file=str(config)
        )
        assert changed is True
        assert config.read_text() == GRUB
        assert not (tmp_path / "grub.bak").exists()
        assert "Would update" in msg

    def test_an_existing_backup_blocks_the_run(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        (tmp_path / "grub.bak").write_text(GRUB)
        module = self._module(mocker)
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "grub", text_to_add="nosmt", config_file=str(config)
            )
        assert "Backup file" in module.fail_json.call_args.kwargs["msg"]
        assert config.read_text() == GRUB

    def test_a_no_op_ignores_a_stale_backup(self, tmp_path, mocker):
        """A leftover .bak must not abort a run that changes nothing."""
        config = tmp_path / "grub"
        config.write_text(GRUB_ALL)
        (tmp_path / "grub.bak").write_text(GRUB_ALL)
        module = self._module(mocker)
        changed, msg = bootloader_mod.apply(
            module, "grub", text_to_add="quiet", config_file=str(config)
        )
        assert changed is False
        assert "No changes" in msg
        module.fail_json.assert_not_called()

    def test_a_missing_config_file_fails(self, tmp_path, mocker):
        module = self._module(mocker)
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "grub", text_to_add="nosmt", config_file=str(tmp_path / "gone")
            )
        assert "does not exist" in module.fail_json.call_args.kwargs["msg"]

    def test_unsupported_bootloader_fails(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        module = self._module(mocker)
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "qboot", text_to_add="nosmt", config_file=str(config)
            )
        assert "Unsupported bootloader" in module.fail_json.call_args.kwargs["msg"]

    def test_an_unknown_type_without_a_config_file_fails(self, mocker):
        module = self._module(mocker)
        with pytest.raises(SystemExit):
            bootloader_mod.apply(module, "qboot", text_to_add="nosmt")
        assert (
            "Could not determine config file path"
            in module.fail_json.call_args.kwargs["msg"]
        )

    def test_an_unreadable_config_fails(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        module = self._module(mocker)
        mocker.patch("bootloader_mod.open", side_effect=OSError("permission denied"))
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "grub", text_to_add="nosmt", config_file=str(config)
            )
        assert "Failed to read config file" in module.fail_json.call_args.kwargs["msg"]
        assert config.read_text() == GRUB

    def test_a_failed_write_restores_the_backup(self, tmp_path, mocker):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        module = self._module(mocker)

        def open_file(path, mode="r", *args, **kwargs):
            if "w" in mode:
                raise OSError("disk full")
            return open(path, mode, *args, **kwargs)

        mocker.patch("bootloader_mod.open", side_effect=open_file)
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "grub", text_to_add="nosmt", config_file=str(config)
            )
        assert "Failed to write" in module.fail_json.call_args.kwargs["msg"]
        assert config.read_text() == GRUB
        assert not (tmp_path / "grub.bak").exists()

    def test_a_failed_restore_still_reports_the_write_failure(self, tmp_path, mocker):
        """A failed backup restore must not mask the write error."""
        config = tmp_path / "grub"
        config.write_text(GRUB)
        module = self._module(mocker)

        def open_file(path, mode="r", *args, **kwargs):
            if "w" in mode:
                raise OSError("disk full")
            return open(path, mode, *args, **kwargs)

        mocker.patch("bootloader_mod.open", side_effect=open_file)
        mocker.patch(
            "bootloader_mod.shutil.move", side_effect=OSError("restore failed")
        )
        with pytest.raises(SystemExit):
            bootloader_mod.apply(
                module, "grub", text_to_add="nosmt", config_file=str(config)
            )
        assert "Failed to write" in module.fail_json.call_args.kwargs["msg"]


class TestModuleEntry:
    def _module(self, mocker, params, paths):
        module = mocker.Mock()
        module.params = {
            "text_to_add": None,
            "text_to_remove": None,
            "check_args": None,
            "bootloader": "auto",
            "config_file": None,
            **params,
        }
        module.check_mode = False
        module.fail_json = mocker.Mock(side_effect=SystemExit)
        # Ansible's exit_json raises SystemExit; that is what stops main().
        module.exit_json = mocker.Mock(side_effect=SystemExit)
        mocker.patch("bootloader_mod.os.path.exists", side_effect=exists(*paths))
        mocker.patch("bootloader_mod.AnsibleModule", return_value=module)
        return module

    def _grub_file(self, tmp_path, mocker, params):
        config = tmp_path / "grub"
        config.write_text(GRUB)
        return config, self._module(
            mocker,
            {"config_file": str(config), **params},
            ("/etc/default/grub", str(config)),
        )

    def test_auto_detection_reports_args_exist(self, tmp_path, mocker):
        config, module = self._grub_file(tmp_path, mocker, {"check_args": "quiet"})
        with pytest.raises(SystemExit):
            bootloader_mod.main()
        kwargs = module.exit_json.call_args.kwargs
        assert kwargs["args_exist"] is True
        assert kwargs["bootloader_type"] == "grub"
        assert kwargs["changed"] is False
        assert config.read_text() == GRUB

    def test_check_args_never_modifies_the_config(self, tmp_path, mocker):
        config, module = self._grub_file(tmp_path, mocker, {"check_args": "nosmt"})
        with pytest.raises(SystemExit):
            bootloader_mod.main()
        assert module.exit_json.call_count == 1
        assert module.exit_json.call_args.kwargs["args_exist"] is False
        assert config.read_text() == GRUB
        assert not (tmp_path / "grub.bak").exists()

    def test_add_reports_the_bootloader_and_path(self, tmp_path, mocker):
        config, module = self._grub_file(tmp_path, mocker, {"text_to_add": "nosmt"})
        with pytest.raises(SystemExit):
            bootloader_mod.main()
        kwargs = module.exit_json.call_args.kwargs
        assert kwargs["changed"] is True
        assert kwargs["bootloader_type"] == "grub"
        assert kwargs["config_file"] == str(config)
        assert "nosmt" in config.read_text()

    def test_no_bootloader_fails(self, mocker):
        module = self._module(mocker, {"text_to_add": "nosmt"}, ())
        with pytest.raises(SystemExit):
            bootloader_mod.main()
        assert "No supported bootloader" in module.fail_json.call_args.kwargs["msg"]
