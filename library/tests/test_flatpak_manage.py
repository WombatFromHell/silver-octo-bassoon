"""Behaviour tests for flatpak_manage, driven through run_module().

The fake only speaks the flatpak CLI surface (argv + stdout), so the tests pin
the contract with flatpak and with Ansible, not the module's internals.
"""

import pytest

from flatpak_manage import run_module


def flatpak(installed=(), rc=0, list_rc=0, events=None):
    """Fake flatpak: `installed` is what `flatpak list` reports; installs/uninstalls
    return `rc` and are recorded in `events`."""

    def run(argv, check_rc=True):
        if events is not None:
            events.append(list(argv))
        if argv[:4] == ["flatpak", "list", "--app", "--columns=application"]:
            # scope flag is appended by the module; assert it separately
            if list_rc:
                return (list_rc, "", "boom")
            return (0, "\n".join(installed) + ("\n" if installed else ""), "")
        return (rc, "", "boom" if rc else "")

    return run


def module(mocker, params, installed=(), rc=0, list_rc=0, events=None):
    mock = mocker.Mock()
    mock.params = {
        "packages": [],
        "scope": "user",
        "state": "present",
        "remove_extra": False,
        "skip_packages": [],
        **params,
    }
    mock.check_mode = False
    mock.fail_json = mocker.Mock(side_effect=SystemExit)
    mock.exit_json = mocker.Mock()
    mock.run_command = mocker.Mock(side_effect=flatpak(installed, rc, list_rc, events))
    mocker.patch("flatpak_manage.AnsibleModule", return_value=mock)
    return mock


class TestListing:
    def test_scope_selects_the_flatpak_list_flag(self, mocker):
        events = []
        module(mocker, {"scope": "system"}, events=events)
        run_module()
        assert events == [
            ["flatpak", "list", "--app", "--columns=application", "--system"]
        ]

    def test_installed_apps_are_read_from_the_application_column(self, mocker):
        mock = module(mocker, {"packages": ["a", "b"]}, installed=["a", "b"])
        run_module()
        assert mock.exit_json.call_args.kwargs["added"] == []
        assert mock.exit_json.call_args.kwargs["changed"] is False


class TestPresent:
    def test_missing_packages_are_installed(self, mocker):
        events = []
        mock = module(
            mocker,
            {"packages": ["new.app", "old.app"], "scope": "user"},
            installed=["old.app"],
            events=events,
        )
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["added"] == ["new.app"]
        assert result["changed"] is True
        assert result["kept"] == []
        assert events == [
            ["flatpak", "list", "--app", "--columns=application", "--user"],
            ["flatpak", "install", "--user", "-y", "new.app"],
        ]

    def test_install_failure_fails_the_module(self, mocker):
        mock = module(mocker, {"packages": ["new.app"]}, rc=1)
        with pytest.raises(SystemExit):
            run_module()
        assert "Failed to install new.app" in mock.fail_json.call_args.kwargs["msg"]

    def test_without_remove_extra_extras_are_reported_as_kept(self, mocker):
        events = []
        mock = module(
            mocker,
            {"packages": ["wanted.app"], "remove_extra": False},
            installed=["wanted.app", "extra.app"],
            events=events,
        )
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["kept"] == ["extra.app"]
        assert result["removed"] == []
        assert result["changed"] is False
        assert "kept 1" in result["message"]
        assert len(events) == 1

    def test_remove_extra_removes_unlisted_apps(self, mocker):
        events = []
        mock = module(
            mocker,
            {"packages": ["wanted.app"], "remove_extra": True},
            installed=["wanted.app", "junk.app"],
            events=events,
        )
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["removed"] == ["junk.app"]
        assert result["changed"] is True
        assert events == [
            ["flatpak", "list", "--app", "--columns=application", "--user"],
            ["flatpak", "uninstall", "--user", "-y", "junk.app"],
        ]

    def test_remove_extra_leaves_skipped_apps_alone(self, mocker):
        events = []
        mock = module(
            mocker,
            {
                "packages": ["wanted.app"],
                "remove_extra": True,
                "skip_packages": ["hold.app"],
            },
            installed=["wanted.app", "junk.app", "hold.app"],
            events=events,
        )
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["removed"] == ["junk.app"]
        assert result["skipped"] == ["hold.app"]
        assert ["flatpak", "uninstall", "--user", "-y", "hold.app"] not in events

    def test_uninstall_failure_fails_the_module(self, mocker):
        mock = module(
            mocker, {"packages": [], "remove_extra": True}, installed=["junk.app"], rc=1
        )
        with pytest.raises(SystemExit):
            run_module()
        assert "Failed to uninstall junk.app" in mock.fail_json.call_args.kwargs["msg"]

    def test_empty_desire_changes_nothing(self, mocker):
        mock = module(mocker, {"packages": []})
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["changed"] is False
        assert result["message"] == "All packages are in the desired state"


class TestCheckMode:
    def test_check_mode_reports_the_plan_without_running_flatpak(self, mocker):
        events = []
        mock = module(
            mocker,
            {"packages": ["new.app"], "remove_extra": True},
            installed=["junk.app"],
            events=events,
        )
        mock.check_mode = True
        run_module()
        result = mock.exit_json.call_args.kwargs
        assert result["added"] == ["new.app"]
        assert result["removed"] == ["junk.app"]
        assert result["changed"] is True
        assert events == [
            ["flatpak", "list", "--app", "--columns=application", "--user"]
        ]

    def test_a_failing_list_aborts_before_any_change(self, mocker):
        mock = module(mocker, {"packages": ["new.app"]}, list_rc=1)
        with pytest.raises(SystemExit):
            run_module()
        assert "Failed to list" in mock.fail_json.call_args.kwargs["msg"]
        mock.exit_json.assert_not_called()
