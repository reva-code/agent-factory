"""Package skills for other tools: Agent Skills (SKILL.md) and Claude Code plugins.

Archives are byte-for-byte deterministic (fixed timestamps), so a skill version always has the same sha256.
"""

import hashlib
import io
import json
import re
import zipfile

from app.schemas import SkillOut

PLUGIN_PREFIX = "af-"  # marketplace names of plugins published by the Agent Factory
_EPOCH = (1980, 1, 1, 0, 0, 0)


def skill_slug(skill_id: str) -> str:
    """Agent Skills / plugin names: lowercase letters, digits and hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", skill_id.lower()).strip("-")[:60] or "skill"


def plugin_name(skill_id: str) -> str:
    return f"{PLUGIN_PREFIX}{skill_slug(skill_id)}"


def plugin_version(skill: SkillOut) -> str:
    return f"{skill.version}.0.0"


def skill_md(skill: SkillOut) -> str:
    desc = (skill.description or skill.name).replace("\n", " ")[:1024]
    parts = [f"---\nname: {skill_slug(skill.id)}\ndescription: {json.dumps(desc)}\n---", f"# {skill.name}"]
    if skill.instructions:
        parts.append(skill.instructions)
    if skill.tool:
        parts.append(f"## Tool\nAgents with this skill get the `{skill.tool['name']}` tool "
                     f"(implementation: `{skill.tool_impl}`).\n\n```json\n{json.dumps(skill.tool, indent=2)}\n```")  # fmt: skip
    if skill.tags:
        parts.append("Tags: " + ", ".join(skill.tags))
    parts.append(f"_Agent Factory skill `{skill.id}`, version {skill.version}._")
    return "\n\n".join(parts) + "\n"


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(files):
            info = zipfile.ZipInfo(path, date_time=_EPOCH)
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, files[path])
    return buf.getvalue()


def skill_archive(skill: SkillOut) -> bytes:
    """Agent Skills format: <name>/SKILL.md."""
    return _zip({f"{skill_slug(skill.id)}/SKILL.md": skill_md(skill)})


def plugin_manifest(skill: SkillOut) -> dict:
    return {
        "name": plugin_name(skill.id),
        "version": plugin_version(skill),
        "description": skill.description or skill.name,
        "author": {"name": "Agent Factory"},
        "keywords": list(skill.tags),
    }


def plugin_archive(skill: SkillOut) -> bytes:
    """Claude Code plugin: .claude-plugin/plugin.json + skills/<name>/SKILL.md at the archive root."""
    return _zip({
        ".claude-plugin/plugin.json": json.dumps(plugin_manifest(skill), indent=2) + "\n",
        f"skills/{skill_slug(skill.id)}/SKILL.md": skill_md(skill),
    })  # fmt: skip


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
