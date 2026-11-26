"""Behaviour tests for tuckr_manage.

Real filesystem for dotfiles/conflict backups (temp HOME), only `module.run_command`
is mocked — tuckr itself is not installed in the test environment.
"""

import json
import os
import time

import pytest

from tuckr_manage import TuckrManager, main


def status_json(symlinked=None, not_symlinked=None, conflicts=None, nonexistent=None):
    return json.dumps(
        {
            "symlinked": symlinked or [],
            "not_symlinked": not_symlinked or [],
            "unsupported": [],
            "conflicts": conflicts or {},
            "nonexistent": nonexistent or [],
        }
    )


@pytest.fixture
def manager(mocker, tmp_path):
    """A manager whose HOME is a real temp dotfiles tree."""
    home = tmp_path / "home"
    (home / ".config" / "dotfiles").mkdir(parents=True)
    mocker.patch.dict(os.environ, {"HOME": str(home)})

    module = mocker.Mock()
    module.check_mode = False
    module.fail_json = mocker.Mock(side_effect=SystemExit(1))
    module.exit_json = mocker.Mock()
    module.warn = mocker.Mock()
    module.run_command = mocker.Mock(
        return_value=(0, status_json(symlinked=["zed"]), "")
    )

    mgr = TuckrManager(module)
    mgr.home = home
    return mgr


def commands(manager):
    return [call.args[0] for call in manager.module.run_command.call_args_list]


class TestRegistryState:
    """tuckr's own registry decides whether work is needed; disk links do not."""

    def test_fully_symlinked_is_a_no_op(self, manager):
        assert manager.handle_add("zed", force=False, backup=True) is True
        assert manager.result["changed"] is False
        assert "already symlinked" in manager.result["msg"]
        assert commands(manager) == [["tuckr", "status", "--json", "zed"]]

    def test_partially_symlinked_is_added(self, manager):
        manager.module.run_command.return_value = (
            0,
            status_json(symlinked=["zed"], not_symlinked=["zed"]),
            "",
        )
        assert manager.handle_add("zed", force=False, backup=True) is True
        assert manager.result["changed"] is True
        assert commands(manager) == [
            ["tuckr", "status", "--json", "zed"],
            ["tuckr", "add", "-y", "zed"],
        ]

    def test_unknown_group_is_added(self, manager):
        manager.module.run_command.return_value = (
            0,
            status_json(nonexistent=["herdr"]),
            "",
        )
        assert manager.handle_add("herdr", force=False, backup=True) is True
        assert manager.result["changed"] is True
        assert commands(manager) == [
            ["tuckr", "status", "--json", "herdr"],
            ["tuckr", "add", "-y", "herdr"],
        ]

    def test_unparseable_status_is_not_treated_as_managed(self, manager):
        manager.module.run_command.return_value = (0, "not json", "")
        assert manager.handle_add("zed", force=False, backup=True) is True
        assert manager.result["changed"] is True

    def test_missing_dotfiles_root_skips_without_querying_tuckr(self, manager):
        os.environ["HOME"] = str(manager.home.parent / "no-home")
        assert manager.handle_add("zed", force=False, backup=True) is True
        assert manager.result["changed"] is False
        assert "Dotfiles root not found" in manager.result["msg"]
        assert commands(manager) == []


class TestConflictsAndForce:
    """Conflicting targets must be moved out of the way BEFORE --force overwrites them."""

    def test_conflicting_targets_are_backed_up_before_forced_add(
        self, manager, tmp_path
    ):
        target = manager.home / ".config" / "herdr" / "release-notes.json"
        target.parent.mkdir()
        target.write_text("user data")
        manager.module.run_command.return_value = (
            0,
            status_json(
                symlinked=["herdr"],
                not_symlinked=["herdr"],
                conflicts={
                    "herdr": [{"target_path": str(target), "reason": "already exists"}]
                },
            ),
            "",
        )

        assert manager.handle_add("herdr", force=True, backup=True) is True
        assert manager.result["conflicts"] == [str(target)]
        assert manager.result["changed"] is True
        assert not target.exists(), "--force would have destroyed the user's file"
        backups = os.listdir(manager.home / ".tuckr_backups")
        assert backups == ["release-notes.json." + time.strftime("%Y%m%d-%H%M%S")]
        assert (manager.home / ".tuckr_backups" / backups[0]).read_text() == "user data"
        assert commands(manager)[1] == ["tuckr", "add", "--force", "-y", "herdr"]

    def test_backup_false_leaves_conflicting_target_in_place(self, manager):
        target = manager.home / ".config" / "pi" / "settings.json"
        target.parent.mkdir()
        target.write_text("user data")
        manager.module.run_command.return_value = (
            0,
            status_json(
                not_symlinked=["pi"], conflicts={"pi": [{"target_path": str(target)}]}
            ),
            "",
        )

        assert manager.handle_add("pi", force=True, backup=False) is True
        assert target.read_text() == "user data"
        assert commands(manager)[1] == ["tuckr", "add", "--force", "-y", "pi"]

    def test_conflicts_without_force_stay_in_the_result(self, manager):
        target = manager.home / ".config" / "systemd" / "default.target"
        manager.module.run_command.side_effect = [
            (
                0,
                status_json(
                    not_symlinked=["systemd"],
                    conflicts={"systemd": [{"target_path": str(target)}]},
                ),
                "",
            ),
            (1, "", "conflict: already exists"),
        ]
        assert manager.handle_add("systemd", force=False, backup=True) is False
        assert manager.result["conflicts"] == [str(target)]
        assert manager.result["msg"] == "conflict: already exists"
        assert commands(manager)[1] == ["tuckr", "add", "-y", "systemd"]

    def test_a_failed_forced_add_puts_the_backed_up_file_back(self, manager):
        """tuckr did not take the file over, so the moved-away file must be back in place."""
        target = manager.home / ".config" / "zed" / "config.toml"
        target.parent.mkdir()
        target.write_text("user data")
        manager.module.run_command.side_effect = [
            (
                0,
                status_json(
                    not_symlinked=["zed"],
                    conflicts={"zed": [{"target_path": str(target)}]},
                ),
                "",
            ),
            (1, "", "add failed"),
        ]

        assert manager.handle_add("zed", force=True, backup=True) is False
        assert target.read_text() == "user data"
        assert os.listdir(manager.home / ".tuckr_backups") == []

    def test_a_partial_backup_restores_what_was_already_moved(self, manager, mocker):
        """A backup that dies halfway must not leave the first file in the backup dir."""
        a = manager.home / ".config" / "zed" / "config.toml"
        b = manager.home / ".config" / "zed" / "extra.toml"
        a.parent.mkdir()
        a.write_text("one")
        b.write_text("two")
        manager.module.run_command.return_value = (
            0,
            status_json(
                not_symlinked=["zed"],
                conflicts={"zed": [{"target_path": str(a)}, {"target_path": str(b)}]},
            ),
            "",
        )
        moves = []

        def move(src, dst):
            moves.append(src)
            if len(moves) == 2:
                raise OSError("disk full")
            os.rename(src, dst)

        mocker.patch("tuckr_manage.shutil.move", side_effect=move)

        assert manager.handle_add("zed", force=True, backup=True) is False
        assert a.read_text() == "one"
        assert b.exists()
        assert os.listdir(manager.home / ".tuckr_backups") == []

    def test_a_restore_failure_fails_the_module(self, manager, mocker):
        """If the file cannot be put back, the module must fail loudly, not silently."""
        target = manager.home / ".config" / "zed" / "config.toml"
        target.parent.mkdir()
        target.write_text("user data")
        manager.module.run_command.side_effect = [
            (
                0,
                status_json(
                    not_symlinked=["zed"],
                    conflicts={"zed": [{"target_path": str(target)}]},
                ),
                "",
            ),
            (1, "", "add failed"),
        ]
        moves = []

        def move(src, dst):
            moves.append(src)
            if len(moves) == 2:
                raise OSError("disk full")
            os.rename(src, dst)

        mocker.patch("tuckr_manage.shutil.move", side_effect=move)

        with pytest.raises(SystemExit):
            manager.handle_add("zed", force=True, backup=True)
        assert "Could not restore" in manager.module.fail_json.call_args.kwargs["msg"]

    def test_failed_forced_add_reports_the_error(self, manager):
        manager.module.run_command.side_effect = [
            (
                0,
                status_json(
                    not_symlinked=["zed"], conflicts={"zed": [{"target_path": "/nope"}]}
                ),
                "",
            ),
            (1, "", "force failed"),
        ]
        assert manager.handle_add("zed", force=True, backup=True) is False
        assert manager.result["msg"] == "force failed"
        assert manager.result["changed"] is False

    def test_backup_failure_refuses_the_force_add(self, manager, mocker):
        """A backup that fails must not let --force destroy the user's file."""
        target = manager.home / ".config" / "zed" / "config.toml"
        target.parent.mkdir()
        target.write_text("x")
        manager.module.run_command.return_value = (
            0,
            status_json(
                not_symlinked=["zed"], conflicts={"zed": [{"target_path": str(target)}]}
            ),
            "",
        )
        mocker.patch("tuckr_manage.shutil.move", side_effect=OSError("disk full"))

        assert manager.handle_add("zed", force=True, backup=True) is False
        assert "backup" in manager.result["msg"]
        assert target.exists()
        assert commands(manager) == [["tuckr", "status", "--json", "zed"]]


class TestExecutionModes:
    def test_check_mode_queries_state_but_changes_nothing(self, manager):
        manager.check_mode = True
        manager.module.run_command.return_value = (
            0,
            status_json(not_symlinked=["zed"]),
            "",
        )

        assert manager.handle_add("zed", force=True, backup=True) is True
        assert manager.result["changed"] is True
        assert "Would add" in manager.result["msg"]
        assert commands(manager) == [["tuckr", "status", "--json", "zed"]]

    def test_add_failure_without_conflicts_fails_the_module(self, manager):
        manager.module.run_command.side_effect = [
            (0, "tuckr 1.0", ""),
            (0, status_json(nonexistent=["zed"]), ""),
            (1, "", "boom"),
        ]
        with pytest.raises(SystemExit):
            manager.execute(name="zed", force=False, backup=True)
        manager.module.fail_json.assert_called_once()
        assert manager.module.fail_json.call_args.kwargs["msg"] == "boom"

    def test_a_failed_add_is_fatal_even_when_conflicts_were_backed_up(self, manager):
        """After a successful backup the conflicts are gone, so rc != 0 is a real error."""
        manager.module.run_command.side_effect = [
            (0, "tuckr 1.0", ""),
            (
                0,
                status_json(
                    not_symlinked=["zed"], conflicts={"zed": [{"target_path": "/nope"}]}
                ),
                "",
            ),
            (1, "", "boom"),
        ]
        with pytest.raises(SystemExit):
            manager.execute(name="zed", force=True, backup=True)
        manager.module.fail_json.assert_called_once()
        assert manager.module.fail_json.call_args.kwargs["msg"] == "boom"

    def test_missing_tuckr_fails_before_any_state_query(self, manager):
        manager.module.run_command.return_value = (1, "", "not found")
        with pytest.raises(SystemExit):
            manager.execute(name="zed", force=False, backup=True)
        assert commands(manager) == [["tuckr", "--version"]]


class TestMain:
    def test_main_exits_with_the_manager_result(self, mocker):
        run_command = mocker.Mock(return_value=(0, status_json(symlinked=["zed"]), ""))
        module = mocker.Mock()
        module.params = {"name": "zed", "force": False, "backup": True}
        module.check_mode = False
        module.run_command = run_command
        module.fail_json = mocker.Mock(side_effect=SystemExit(1))
        mocker.patch("tuckr_manage.AnsibleModule", return_value=module)

        main()

        module.exit_json.assert_called_once()
        assert module.exit_json.call_args.kwargs["changed"] is False
        assert (
            module.exit_json.call_args.kwargs["msg"]
            == "Config for 'zed' already symlinked"
        )
