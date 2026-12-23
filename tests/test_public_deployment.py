import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

import pytest

from workbench import settings as settings_module


ROOT = Path(__file__).resolve().parent.parent


def load_audit():
    path = ROOT / "scripts" / "public_repo_audit.py"
    spec = importlib.util.spec_from_file_location("public_repo_audit_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def base_settings(tmp_path):
    value = {
        "host": "127.0.0.1",
        "port": 8767,
        "local_no_auth": True,
        "trusted_lan_no_auth": False,
        "secure_cookie": False,
        "allowed_hosts": ["127.0.0.1", "localhost"],
        "source_roots": [],
        "engine": "C:/local-engine",
        "backup_destination": "",
    }
    (tmp_path / "settings.json").write_text(json.dumps(value), encoding="utf-8")


def test_production_settings_can_be_supplied_by_environment(tmp_path, monkeypatch):
    base_settings(tmp_path)
    monkeypatch.setattr(settings_module, "ROOT", tmp_path)
    monkeypatch.setenv("MATERIAL_HOST", "0.0.0.0")
    monkeypatch.setenv("MATERIAL_PORT", "9443")
    monkeypatch.setenv("MATERIAL_LOCAL_NO_AUTH", "0")
    monkeypatch.setenv("MATERIAL_TRUSTED_LAN_NO_AUTH", "1")
    monkeypatch.setenv("MATERIAL_SECURE_COOKIE", "1")
    monkeypatch.setenv("MATERIAL_ALLOWED_HOSTS", "media.example.com,127.0.0.1")
    monkeypatch.setenv("MATERIAL_ENGINE", "D:/jingcang-engine")
    monkeypatch.setenv("MATERIAL_SOURCE_ROOTS", "D:/media;E:/shared-media")
    monkeypatch.setenv("MATERIAL_BACKUP_DESTINATION", "D:/jingcang-backups")
    monkeypatch.setenv("MATERIAL_DATA", str(tmp_path / "runtime-data"))

    value = settings_module.settings()

    assert value["host"] == "0.0.0.0"
    assert value["port"] == 9443
    assert value["local_no_auth"] is False
    assert value["trusted_lan_no_auth"] is True
    assert value["secure_cookie"] is True
    assert value["allowed_hosts"] == ["media.example.com", "127.0.0.1"]
    assert value["source_roots"] == ["D:/media", "E:/shared-media"]
    assert value["engine"] == Path("D:/jingcang-engine").resolve()
    assert value["backup_destination"] == "D:/jingcang-backups"
    assert value["data"] == (tmp_path / "runtime-data").resolve()


def test_invalid_boolean_environment_value_is_rejected(tmp_path, monkeypatch):
    base_settings(tmp_path)
    monkeypatch.setattr(settings_module, "ROOT", tmp_path)
    monkeypatch.setenv("MATERIAL_SECURE_COOKIE", "sometimes")

    with pytest.raises(ValueError, match="MATERIAL_SECURE_COOKIE"):
        settings_module.settings()


def test_framework_tools_follow_deployment_environment(tmp_path):
    engine = tmp_path / "engine"
    node = tmp_path / "node.exe"
    legacy = tmp_path / "legacy"
    environment = dict(
        os.environ,
        MATERIAL_ENGINE=str(engine),
        MATERIAL_NODE=str(node),
        MATERIAL_LEGACY_FRAMEWORK=str(legacy),
    )
    command = (
        "from workbench import framework_intake as i; "
        "import json; print(json.dumps([str(i.FFMPEG),str(i.NODE),str(i.LEGACY)]))"
    )
    result = subprocess.run(
        [sys.executable, "-c", command],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert json.loads(result.stdout) == [
        str((engine / "tools/ffmpeg/bin/ffmpeg.exe").resolve()),
        str(node.resolve()),
        str(legacy.resolve()),
    ]


def test_public_ci_creates_runtime_settings_before_importing_workbench():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    configure = workflow.index("Configure CI settings")
    tests = workflow.index("Run core tests")
    assert configure < tests
    assert "Copy-Item settings.example.json settings.json" in workflow
    assert "MATERIAL_ENGINE: ${{ github.workspace }}" in workflow
    assert (ROOT / "configs" / "eye_mask.json").is_file()


def test_github_pages_links_to_authenticated_online_workbench():
    workflow_path = ROOT / ".github" / "workflows" / "pages.yml"
    portal_path = ROOT / "site" / "index.html"

    assert workflow_path.is_file()
    assert portal_path.is_file()

    workflow = workflow_path.read_text(encoding="utf-8")
    portal = portal_path.read_text(encoding="utf-8")

    assert "branches: [main]" in workflow
    assert "paths:" not in workflow
    assert "workflow_dispatch:" in workflow
    assert "pages: write" in workflow
    assert "id-token: write" in workflow
    assert "actions/upload-pages-artifact@v3" in workflow
    assert "actions/deploy-pages@v4" in workflow
    assert "path: site" in workflow

    assert "镜仓" in portal
    assert "https://pc-202606171105.tailfad752.ts.net/" in portal
    assert "archive/refs/heads/main.zip" in portal
    assert "登录员工账号" in portal
    assert "GitHub 页面是公开入口" in portal
    assert not (ROOT / "site" / "CNAME").exists()


def test_windows_auto_update_installer_schedules_verified_local_sync():
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the Windows deployment contract")

    installer = ROOT / "deploy" / "windows" / "install-auto-update.ps1"
    assert installer.is_file()

    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(installer),
            "-RepositoryRoot",
            str(ROOT),
            "-Python",
            powershell,
            "-DryRun",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    plan = json.loads(result.stdout)

    assert plan["task_name"] == "Jingcang Auto Update"
    assert plan["principal"] == "S4U"
    assert plan["interval_minutes"] == 15
    assert PureWindowsPath(plan["git"]).is_absolute()
    assert PureWindowsPath(plan["repository_root"]).is_absolute()
    assert plan["repository_root"] in plan["command"]
    assert plan["triggers"] == ["startup", "every-15-minutes"]
    assert "pull-and-verify.ps1" in plan["command"]
    assert '-CentralTaskName "Jingcang Central Server"' in plan["command"]
    assert '-Git "' in plan["command"]

    script = installer.read_text(encoding="utf-8")
    assert "-LogonType S4U" in script
    assert "RunOnlyIfIdle" not in script
    assert "-AllowStartIfOnBatteries" in script
    assert "-DontStopIfGoingOnBatteries" in script


def test_windows_updater_validates_target_before_activation():
    updater = (ROOT / "deploy" / "windows" / "pull-and-verify.ps1").read_text(
        encoding="utf-8"
    )

    validation = updater.index("& $Git worktree add")
    activation = updater.index("& $Git merge --ff-only")
    assert validation < activation
    assert "public-ci" in updater
    assert "scripts\\public_repo_audit.py" in updater
    assert "update-status.json" in updater
    assert "CentralTaskName" in updater
    assert "restart-central.ps1" in updater
    assert updater.index("CentralTaskName") < updater.index("RestartLocal")
    assert "Write-UpdateStatus -Status 'checking'" in updater
    assert "[string]$Git" in updater
    assert "& $Git fetch" in updater
    assert "Production checkout has local changes" in updater


def test_windows_updater_rolls_back_a_failed_activation():
    updater = (ROOT / "deploy" / "windows" / "pull-and-verify.ps1").read_text(
        encoding="utf-8"
    )

    assert "$activated = $true" in updater
    assert "& $Git reset --hard $current" in updater
    assert "Rollback restored" in updater


def test_central_restart_preserves_team_access_and_verifies_loaded_process():
    restart = ROOT / "deploy" / "windows" / "restart-central.ps1"
    assert restart.is_file()
    script = restart.read_text(encoding="utf-8")

    assert "central-server-plan.json" in script
    assert "Stop-ScheduledTask" in script
    assert "Start-ScheduledTask" in script
    assert "/api/bootstrap" in script
    assert "trusted_lan_device" in script
    assert "server-status.json" in script
    assert "pid" in script
    assert "start.ps1" not in script


def test_windows_central_server_installer_produces_safe_lan_plan():
    powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not powershell:
        pytest.skip("PowerShell is required for the Windows deployment contract")

    installer = ROOT / "deploy" / "windows" / "install-central-server.ps1"
    assert installer.is_file()
    assert (ROOT / "部署中央服务器.cmd").is_file()

    result = subprocess.run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(installer),
            "-RepositoryRoot",
            str(ROOT),
            "-Python",
            powershell,
            "-LanAddress",
            "192.168.5.10",
            "-DryRun",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    plan = json.loads(result.stdout)

    assert plan["task_name"] == "Jingcang Central Server"
    assert plan["listen_address"] == "0.0.0.0"
    assert plan["access_url"] == "http://192.168.5.10:8767/"
    assert plan["local_no_auth"] is False
    assert plan["trusted_lan_no_auth"] is True
    assert plan["secure_cookie"] is False
    assert plan["requires_existing_admin"] is False
    assert "start-central.ps1" in plan["command"]


def test_central_launcher_uses_trusted_lan_no_auth_and_configured_network_binding():
    launcher = (ROOT / "deploy" / "windows" / "start-central.ps1").read_text(
        encoding="utf-8"
    )
    start = (ROOT / "start.ps1").read_text(encoding="utf-8")

    assert "MATERIAL_LOCAL_NO_AUTH = '0'" in launcher
    assert "MATERIAL_TRUSTED_LAN_NO_AUTH = '1'" in launcher
    assert "MATERIAL_HOST = '0.0.0.0'" in launcher
    assert "MATERIAL_ALLOWED_HOSTS" in launcher
    assert "& $pythonPath -m uvicorn workbench.api:app --host 0.0.0.0" in launcher
    assert "Start-Process -FilePath $pythonPath -ArgumentList '-m workbench.worker'" in launcher
    assert "start.ps1" not in launcher
    assert "if ($env:MATERIAL_HOST) { $config.host = $env:MATERIAL_HOST }" in start
    assert "$env:MATERIAL_LOCAL_NO_AUTH" in start
    assert "--host ' + $config.host" in start
    assert "MATERIAL_TRUSTED_LAN_NO_AUTH" in start


def test_central_launcher_enables_only_the_three_column_copy_ai_pipeline():
    launcher = (ROOT / "deploy" / "windows" / "start-central.ps1").read_text(
        encoding="utf-8"
    )

    assert "AI_API_CALL_POLICY = 'off'" in launcher
    assert "MATERIAL_COPY_AI_POLICY = 'allowed'" in launcher


def test_central_installer_health_checks_task_and_rolls_back_failed_install():
    installer = (ROOT / "deploy" / "windows" / "install-central-server.ps1").read_text(
        encoding="utf-8"
    )

    register = installer.index("Register-ScheduledTask")
    launch = installer.index("Start-ScheduledTask")
    verify = installer.index("/api/bootstrap")
    assert register < launch < verify
    assert "Unregister-ScheduledTask" in installer
    assert "Stop-ScheduledTask" in installer


def test_central_installer_recovers_when_the_server_process_exits():
    installer = (ROOT / "deploy" / "windows" / "install-central-server.ps1").read_text(
        encoding="utf-8"
    )

    assert "New-ScheduledTaskTrigger -AtLogOn" in installer
    assert "New-ScheduledTaskTrigger -Once" in installer
    assert "-RepetitionInterval (New-TimeSpan -Minutes 5)" in installer
    assert "-RestartCount 3" in installer
    assert "-RestartInterval (New-TimeSpan -Minutes 1)" in installer
    assert "-LogonType S4U" in installer
    assert "-AllowStartIfOnBatteries" in installer
    assert "-DontStopIfGoingOnBatteries" in installer


def test_browser_login_copy_describes_central_team_access():
    browser_app = (ROOT / "web" / "browse-app.js").read_text(encoding="utf-8")

    assert "账号访问 · 数据集中保存" in browser_app
    assert "仅本机试运行 · 暂未向局域网或公网开放" not in browser_app


def test_public_audit_rejects_private_files_and_real_tokens(tmp_path):
    audit = load_audit()
    (tmp_path / "unsafe.py").write_text(
        'TOKEN = "' + "ghp_" + '1234567890abcdefghijklmnopqrstuv"', encoding="utf-8"
    )
    issues = audit.audit_paths(
        tmp_path,
        [
            "workbench/api.py",
            "AGENTS.md",
            "settings.json",
            "data/library.db",
            "workbench/old.py.bak",
            "assets/models/isnet-general-use.onnx",
            "docs/internal-report.md",
            "unsafe.py",
        ],
    )

    assert {(issue.path, issue.kind) for issue in issues} == {
        ("AGENTS.md", "private_path"),
        ("settings.json", "private_path"),
        ("data/library.db", "private_path"),
        ("workbench/old.py.bak", "private_path"),
        ("assets/models/isnet-general-use.onnx", "private_path"),
        ("docs/internal-report.md", "private_path"),
        ("unsafe.py", "secret"),
    }
