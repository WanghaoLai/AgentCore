"""Managed Skill drafts and release snapshots; native contextual loading."""

import hashlib
import json
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from nanobot.agent.skill_metadata import SKILL_NAME
from nanobot.agent.skills import (
    SkillsLoader,
    parse_skill_metadata,
    valid_skill_metadata,
)
from nanobot.runtime_context import RuntimeContextBlock

from app.harness.managers import (
    MAX_SKILL_BYTES,
    MCPConfigError,
    MCPManager,
    SkillRelease,
)
from app.runtime.storage import private_directory, storage_key

CATALOG = Path(__file__).resolve().parents[2] / "business_skills"
NAMES = ("business-research",)


def custom_skill_bytes(name, content):
    name = json.dumps(name)
    description = json.dumps(content.description, ensure_ascii=False)
    requires_mcp = json.dumps(content.requires_knowledge_mcp)
    try:
        data = (
            f"---\nname: {name}\ndescription: {description}\nmetadata:\n"
            f"  agentcore:\n    requires_knowledge_mcp: {requires_mcp}\n---\n\n"
            f"{content.body}"
        ).encode()
    except UnicodeError:
        raise MCPConfigError("invalid_skill") from None
    if len(data) > MAX_SKILL_BYTES:
        raise MCPConfigError("skill_too_large")
    return data


def read_skill(path, name):
    for entry in (path.parent.parent.parent, path.parent.parent, path.parent, path):
        if entry.is_symlink():
            raise MCPConfigError()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise MCPConfigError()
        data = stream.read(MAX_SKILL_BYTES + 1)
    if len(data) > MAX_SKILL_BYTES or {p.name for p in path.parent.iterdir()} != {
        "SKILL.md"
    }:
        raise MCPConfigError()
    metadata = parse_skill_metadata(data.decode("utf-8"))
    if metadata is None or not valid_skill_metadata(metadata, name):
        raise MCPConfigError()
    extensions = metadata.get("metadata")
    if (
        not isinstance(extensions, dict)
        or not isinstance(extensions.get("agentcore"), dict)
        or type(extensions["agentcore"].get("requires_knowledge_mcp")) is not bool
    ):
        raise MCPConfigError()
    return data


def write_release(root, name, data):
    directory = private_directory(root, "skills", name)
    target = directory / "SKILL.md"
    if target.exists() or target.is_symlink():
        if read_skill(target, name) != data:
            raise MCPConfigError()
        return
    temporary = directory / ("." + uuid4().hex + ".tmp")
    try:
        descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o400)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


@dataclass(frozen=True, slots=True)
class SkillSnapshot:
    entries: tuple[tuple[str, str, bytes], ...]

    def provider(self, workspace, session_id):
        # A separate native loader uses immutable releases inside this private
        # workspace. No canonical skills/ directory is replaced or shadowed.
        existing = {s["name"] for s in SkillsLoader(workspace).list_skills(False)}
        if any(name in existing for name, _, _ in self.entries):
            raise MCPConfigError("skill_conflict")
        loaders = []
        for name, digest, content in self.entries:
            root = private_directory(workspace, ".managed-skills", digest)
            write_release(root, name, content)
            loader = SkillsLoader(root, builtin_skills_dir=root / "no-builtin-skills")
            # Only the frozen managed name can enter this provider's output.
            loaders.append((name, loader))

        async def provide(request):
            if request.session_key != "agentcore:" + session_id:
                raise MCPConfigError()
            blocks = []
            for name, loader in loaders:
                with loader.snapshot():
                    if name not in {s["name"] for s in loader.list_skills()}:
                        continue
                    invoked = loader.get_explicitly_invoked_skills(
                        request.original_user_text or ""
                    )
                    if name in invoked or name in loader.get_always_skills():
                        blocks.append(loader.load_skills_for_context([name]))
                    else:
                        blocks.append(
                            f"Available managed skill: ${name} — {loader.get_skill_description(name)}. Invoke explicitly to load its instructions."
                        )
            return (
                RuntimeContextBlock(
                    source="agentcore_managed_skills", content="\n\n".join(blocks)
                )
                if blocks
                else None
            )

        return provide


class SkillManager:
    def __init__(self, data_dir):
        self.store = MCPManager(data_dir)

    def _root(self, tenant, digest):
        return (
            self.store.data_dir.resolve()
            / "skills"
            / "releases"
            / storage_key([tenant])
            / digest
        )

    def _read(self, tenant, release):
        root = self._root(tenant, release.sha256)
        for parent in (root.parent.parent.parent, root.parent.parent, root.parent):
            if parent.is_symlink():
                raise MCPConfigError()
        data = read_skill(root / "skills" / release.name / "SKILL.md", release.name)
        if hashlib.sha256(data).hexdigest() != release.sha256:
            raise MCPConfigError()
        return data

    def catalog(self, document=None):
        result = []
        # Native source precedence is checked before publishing a reserved name.
        existing = {s["name"] for s in SkillsLoader(CATALOG.parent).list_skills(False)}
        for name in NAMES:
            if name in existing:
                raise MCPConfigError("skill_conflict")
            data = read_skill(CATALOG / name / "SKILL.md", name)
            loader = SkillsLoader(CATALOG.parent, builtin_skills_dir=CATALOG)
            available, _ = loader.get_skill_availability(name)
            result.append(
                {
                    "name": name,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "description": loader.get_skill_description(name),
                    "source": "repository",
                    "native_available": available,
                }
            )
        if document is not None:
            result.extend(
                {
                    "name": name,
                    "sha256": hashlib.sha256(
                        custom_skill_bytes(name, content)
                    ).hexdigest(),
                    "description": content.description,
                    "source": "workspace",
                }
                for name, content in sorted(document.custom_skills.items())
            )
        return result

    def _release(self, tenant, current, name, data):
        if len(current.skills) >= 16 and not any(
            s.name == name for s in current.skills
        ):
            raise MCPConfigError("skill_limit")
        release = SkillRelease(name=name, sha256=hashlib.sha256(data).hexdigest())
        root = private_directory(
            self.store.data_dir,
            "skills",
            "releases",
            storage_key([tenant]),
            release.sha256,
        )
        write_release(root, name, data)
        return release

    @staticmethod
    def _check_custom_name(name):
        if len(name) > 64 or not SKILL_NAME.fullmatch(name):
            raise MCPConfigError("invalid_skill_name")
        if name in NAMES or any(
            skill["name"] == name
            for skill in SkillsLoader(CATALOG.parent).list_skills(False)
        ):
            raise MCPConfigError("skill_conflict")

    @staticmethod
    def _publishable_draft(name, content, data):
        metadata = parse_skill_metadata(data.decode("utf-8"))
        if not content.description or not content.body.strip():
            raise MCPConfigError("incomplete_skill")
        if not metadata or not valid_skill_metadata(metadata, name):
            raise MCPConfigError("invalid_skill")

    def save_custom(self, tenant, revision, name, content, *, create, publish=False):
        self._check_custom_name(name)
        data = custom_skill_bytes(name, content)
        if publish:
            self._publishable_draft(name, content, data)

        def operation(current):
            exists = name in current.custom_skills
            if create and (
                exists or any(skill.name == name for skill in current.skills)
            ):
                raise MCPConfigError("skill_conflict")
            if not create and not exists:
                raise MCPConfigError("unknown_skill")
            if create and len(current.custom_skills) >= 16:
                raise MCPConfigError("skill_limit")
            changes = {"custom_skills": {**current.custom_skills, name: content}}
            if publish:
                release = self._release(tenant, current, name, data)
                changes["skills"] = tuple(
                    s for s in current.skills if s.name != name
                ) + (release,)
            return changes, None

        return self.store._change(tenant, revision, operation)[0]

    def publish(self, tenant, revision, name, enabled=True):
        def operation(current):
            draft = current.custom_skills.get(name)
            if not enabled:
                previous = next((s for s in current.skills if s.name == name), None)
                if previous is None:
                    raise MCPConfigError("unknown_skill")
                release = previous.model_copy(update={"enabled": False})
            else:
                if draft is not None:
                    self._check_custom_name(name)
                    data = custom_skill_bytes(name, draft)
                    self._publishable_draft(name, draft, data)
                elif name in NAMES:
                    self.catalog()
                    data = read_skill(CATALOG / name / "SKILL.md", name)
                else:
                    raise MCPConfigError("unknown_skill")
                release = self._release(tenant, current, name, data)
            return {
                "skills": tuple(s for s in current.skills if s.name != name)
                + (release,)
            }, release

        return self.store._change(tenant, revision, operation)

    def select(self, tenant, agent, revision, names):
        names = tuple(dict.fromkeys(names))
        if len(names) > 16:
            raise MCPConfigError("limit")

        def operation(current):
            if any(
                name not in {s.name for s in current.skills if s.enabled}
                for name in names
            ):
                raise MCPConfigError("unknown_skill")
            selections = dict(current.skill_selections)
            if names:
                if agent not in selections and len(selections) >= 512:
                    raise MCPConfigError("limit")
                selections[agent] = names
            else:
                selections.pop(agent, None)
            return {"skill_selections": selections}, None

        return self.store._change(tenant, revision, operation)[0]

    def view(self, tenant, agent, document, disabled=()):
        selected = document.selections.get(agent, ())
        knowledge = any(
            s.id in selected
            and s.enabled
            and s.transport == "knowledge"
            and {"search", "get_document"}.issubset(s.tools)
            for s in document.servers
        )
        result = []
        for release in document.skills:
            self._read(tenant, release)
            loader = SkillsLoader(
                self._root(tenant, release.sha256),
                builtin_skills_dir=self._root(tenant, release.sha256)
                / "no-builtin-skills",
            )
            native_available, _ = loader.get_skill_availability(release.name)
            meta = loader.get_skill_metadata(release.name) or {}
            requires_mcp = bool(
                (meta.get("metadata") or {})
                .get("agentcore", {})
                .get("requires_knowledge_mcp")
            )
            reason = (
                "disabled"
                if not release.enabled or release.name in disabled
                else "requirements_missing"
                if not native_available
                else "mcp_unavailable"
                if requires_mcp and not knowledge
                else None
            )
            result.append(
                {
                    **release.model_dump(),
                    "description": loader.get_skill_description(release.name),
                    "source": "workspace"
                    if release.name in document.custom_skills
                    else "repository",
                    "available": reason is None,
                    "reason": reason,
                    "invocation": "$" + release.name,
                }
            )
        return result

    def snapshot(self, tenant, agent, document, disabled=()):
        selected = set(document.skill_selections.get(agent, ()))
        if not selected:
            return SkillSnapshot(())
        document = document.model_copy(
            update={
                "skills": tuple(
                    s
                    for s in document.skills
                    if s.name in selected and s.enabled and s.name not in disabled
                )
            }
        )
        available = {
            s["name"]
            for s in self.view(tenant, agent, document, disabled)
            if s["available"]
        }
        return SkillSnapshot(
            tuple(
                (s.name, s.sha256, self._read(tenant, s))
                for s in document.skills
                if s.name in selected & available
            )
        )
