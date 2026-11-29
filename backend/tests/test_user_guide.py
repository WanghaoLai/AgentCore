"""Keep first-use instructions aligned with shipped controls and defaults."""

import re
import subprocess
from pathlib import Path

import pytest
from app.db.async_engine import SCHEMA_REVISION
from app.services.model_providers import catalog
from app.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
GUIDE = ROOT / "docs/user-guide.md"


def test_source_references_resolve_without_intermediate_documentation():
    links = re.findall(r"\[[^\]]+\]\((\.\./[^)]+)\)", GUIDE.read_text())
    assert links
    for link in links:
        target = (GUIDE.parent / link).resolve()
        assert target.is_relative_to(ROOT) and target.is_file(), link
        assert target.suffix != ".md", link


@pytest.mark.parametrize(
    ("source", "controls"),
    [
        ("views/LoginView.vue", ("登录工作空间", "免登录体验演示空间")),
        ("components/ModelConfigDialog.vue", ("获取模型", "测试连接", "保存配置")),
        ("views/AgentsView.vue", ("创建 Agent", "关联模型", "开始对话")),
        ("views/WorkbenchView.vue", ("添加文本附件", "发送消息", "停止生成")),
        ("views/SessionsView.vue", ("已归档", "恢复会话", "导出 Markdown")),
        ("views/TasksView.vue", ("新建任务", "任务内容", "提交任务")),
        ("views/TaskDetailView.vue", ("重新连接", "确认取消", "安全重试")),
        (
            "views/CapabilitiesView.vue",
            ("Agent 配置", "工作空间管理", "保存 Agent 能力"),
        ),
        (
            "components/CapabilityManagement.vue",
            ("登记知识服务", "发布技能", "删除", "新建技能"),
        ),
        ("components/CustomSkillEditor.vue", ("保存草稿", "保存并发布", "预览")),
    ],
)
def test_quick_start_uses_labels_visible_in_the_current_app(source, controls):
    guide = GUIDE.read_text()
    component = (ROOT / "frontend/src" / source).read_text()
    for control in controls:
        assert control in guide and control in component, control


def test_supported_providers_and_task_status_labels_are_documented():
    guide = GUIDE.read_text()
    assert all(provider["label"] in guide for provider in catalog())
    states = (ROOT / "frontend/src/utils/tasks.ts").read_text().split("} as const;")[0]
    for label in re.findall(r'^  \w+: "([^"]+)",', states, re.MULTILINE):
        assert label in guide, label


def test_admin_instructions_use_current_migration_and_defaults():
    guide = GUIDE.read_text()
    assert f"`{SCHEMA_REVISION}`" in guide
    for field in ("durable_tasks_enabled", "observability_enabled"):
        value = str(Settings.model_fields[field].default).lower()
        assert f"`{field.upper()}={value}`" in guide
    assert "`DURABLE_TASKS_ENABLED=true`" in guide
    assert "用 `./start.sh` 启动前端、API、Relay 和 Worker" in guide
    assert '"--with-tasks"' in (ROOT / "scripts/dev.py").read_text()


def test_admin_shell_examples_parse_as_bash():
    snippets = re.findall(r"```bash\n(.*?)\n```", GUIDE.read_text(), re.DOTALL)
    assert snippets
    for snippet in snippets:
        result = subprocess.run(
            ["bash", "-n"], input=snippet, text=True, capture_output=True, check=False
        )
        assert result.returncode == 0, result.stderr
