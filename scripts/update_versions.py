from __future__ import annotations

import argparse
import json
import re
import tomllib
from collections.abc import Sequence
from pathlib import Path

# (relative_path, pattern, component_key for version)
SOURCE_VERSION_RULES: list[tuple[str, str, str]] = [
    ("src/agent/pyproject.toml", r'^version = "[^"]*"$', "agent"),
    ("src/plugins/aidev_bkplugin/pyproject.toml", r'^version = "[^"]*"$', "bkplugin"),
    (
        "src/plugins/aidev_bkplugin/pyproject.toml",
        r'"aidev-agent>=[^"]*"',
        "agent",
    ),
    ("src/plugins/aidev_wxbot/pyproject.toml", r'^version = "[^"]*"$', "wxbot"),
    (
        "src/plugins/aidev_wxbot/pyproject.toml",
        r'"aidev-bkplugin>=[^"]*"',
        "bkplugin",
    ),
    ("src/plugins/aidev_wxbot/aidev_wxbot/__init__.py", r'^__version__ = "[^"]*"$', "wxbot"),
    ("src/plugins/aidev_ai_blueking/pyproject.toml", r'^version = "[^"]*"$', "ai_blueking"),
]

TEMPLATE_VERSION_RULES: dict[str, list[tuple[str, str, str]]] = {
    "builtin": [
        ("template/builtin/{{cookiecutter.project_name}}/pyproject.toml", r'^version = "[^"]*"$', "template"),
        (
            "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-agent(?P<agent_extras>\[[^"]+\])?==[^"]*"',
            "agent",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-bkplugin==[^"]*"',
            "bkplugin",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-wxbot==[^"]*"',
            "wxbot",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-ai-blueking==[^"]*"',
            "ai_blueking",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-agent(?P<agent_extras>\[[^\]"]+\])?==.*"?$',
            "agent",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-ai-blueking==.*"?$',
            "ai_blueking",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-bkplugin==.*"?$',
            "bkplugin",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-wxbot==.*"?$',
            "wxbot",
        ),
        (
            "template/builtin/{{cookiecutter.project_name}}/VERSION",
            r"^.+$",
            "template",
        ),
    ],
    "remote": [
        ("template/remote/{{cookiecutter.project_name}}/pyproject.toml", r'^version = "[^"]*"$', "template"),
        (
            "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-agent(?P<agent_extras>\[[^"]+\])?==[^"]*"',
            "agent",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-bkplugin==[^"]*"',
            "bkplugin",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/pyproject.toml",
            r'"aidev-ai-blueking==[^"]*"',
            "ai_blueking",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-agent(?P<agent_extras>\[[^\]"]+\])?==.*"?$',
            "agent",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-bkplugin==.*"?$',
            "bkplugin",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/requirements.txt",
            r'^"?aidev-ai-blueking==.*"?$',
            "ai_blueking",
        ),
        (
            "template/remote/{{cookiecutter.project_name}}/VERSION",
            r"^.+$",
            "template",
        ),
    ],
}

AVAILABLE_TEMPLATES: tuple[str, ...] = tuple(TEMPLATE_VERSION_RULES.keys())

VERSION_RULES: list[tuple[str, str, str]] = [
    *SOURCE_VERSION_RULES,
    *(rule for rules in TEMPLATE_VERSION_RULES.values() for rule in rules),
]

SOURCE_PACKAGE_VERSION_FILES: dict[str, str] = {
    "agent": "src/agent/pyproject.toml",
    "bkplugin": "src/plugins/aidev_bkplugin/pyproject.toml",
    "wxbot": "src/plugins/aidev_wxbot/pyproject.toml",
    "ai_blueking": "src/plugins/aidev_ai_blueking/pyproject.toml",
}

TEMPLATE_VERSION_TARGETS: dict[str, set[Path]] = {
    "builtin": {
        Path("template/builtin/{{cookiecutter.project_name}}/pyproject.toml"),
        Path("template/builtin/{{cookiecutter.project_name}}/requirements.txt"),
    },
    "remote": {
        Path("template/remote/{{cookiecutter.project_name}}/pyproject.toml"),
        Path("template/remote/{{cookiecutter.project_name}}/requirements.txt"),
    },
}

# `make release_versions VERSION=...` 统一版本时不会触达的组件；
# 这些组件需通过 per-component 参数（如 `aidev_ai_blueking_version=...`）单独发布。
EXCLUDED_FROM_BULK_UPDATE: set[str] = {"ai_blueking"}

ADAPTER_MANIFEST_REL_PATH = Path("template/adapter/manifest.json")
ADAPTER_PYPROJECT_REL_PATH = Path("src/plugins/aidev_agent_adapter/pyproject.toml")
ADAPTER_TEMPLATE_VERSION_REL_PATH = Path("template/remote/{{cookiecutter.project_name}}/ADAPTER_VERSION")

DEFAULT_TEMPLATES: tuple[str, ...] = ("builtin", "remote")
_SAFE_VERSION_RE = re.compile(
    r"^[0-9]+(?:\.[0-9]+)*(?:(?:a|b|rc|dev|post|\.dev|\.post|-dev\.|-rc\.|-beta\.|-alpha\.)[0-9]+)*$"
)
_STRICT_ADAPTER_VERSION_RE = re.compile(
    r"^(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}(?:(?:a|b|rc)(?:0|[1-9][0-9]*))?$"
)


def validate_version(version: str) -> str:
    if not isinstance(version, str) or not _SAFE_VERSION_RE.fullmatch(version):
        raise ValueError(f"Invalid version string: {version!r}")
    return version


def validate_adapter_version(version: str) -> str:
    if not isinstance(version, str) or len(version) > 32 or not _STRICT_ADAPTER_VERSION_RE.fullmatch(version):
        raise ValueError(f"Invalid adapter version string (expected x.y.z or x.y.z{{a|b|rc}}N): {version!r}")
    return version


def parse_templates(templates: str | Sequence[str] | None) -> tuple[str, ...]:
    available = ", ".join(AVAILABLE_TEMPLATES)
    if templates is None:
        return DEFAULT_TEMPLATES

    raw_items = templates.split(",") if isinstance(templates, str) else list(templates)
    if not raw_items or (isinstance(templates, str) and not templates.strip()):
        raise ValueError(f"TEMPLATES cannot be empty (available: {available})")

    resolved: list[str] = []
    for item in raw_items:
        name = item.strip()
        if not name:
            raise ValueError(f"Invalid empty template entry in TEMPLATES={templates!r} (available: {available})")
        if name not in TEMPLATE_VERSION_RULES:
            raise ValueError(f"Unknown template {name!r} (available: {available})")
        if name not in resolved:
            resolved.append(name)
    return tuple(resolved)


def rules_for_templates(templates: Sequence[str]) -> list[tuple[str, str, str]]:
    rules = list(SOURCE_VERSION_RULES)
    for template_name in templates:
        rules.extend(TEMPLATE_VERSION_RULES[template_name])
    return rules


def replacement_for(pattern: str, version: str) -> str:
    if pattern == r"^.+$":
        return version
    if "version =" in pattern or "__version__" in pattern:
        return f'version = "{version}"' if "version =" in pattern else f'__version__ = "{version}"'
    if "aidev-agent>=" in pattern:
        return f'"aidev-agent>={version}"'
    if "aidev-bkplugin>=" in pattern:
        return f'"aidev-bkplugin>={version}"'
    if "aidev-agent(?P<agent_extras>" in pattern:
        if pattern.startswith('^"?'):
            return rf"aidev-agent\g<agent_extras>=={version}"
        return rf'"aidev-agent\g<agent_extras>=={version}"'
    if pattern.startswith(("^aidev-agent==", '^"?aidev-agent==')):
        return f"aidev-agent=={version}"
    if pattern.startswith(("^aidev-ai-blueking==", '^"?aidev-ai-blueking==')):
        return f"aidev-ai-blueking=={version}"
    if pattern.startswith(("^aidev-bkplugin==", '^"?aidev-bkplugin==')):
        return f"aidev-bkplugin=={version}"
    if pattern.startswith(("^aidev-wxbot==", '^"?aidev-wxbot==')):
        return f"aidev-wxbot=={version}"
    if "aidev-agent==" in pattern:
        return f'"aidev-agent=={version}"'
    if "aidev-bkplugin==" in pattern:
        return f'"aidev-bkplugin=={version}"'
    if "aidev-wxbot==" in pattern:
        return f'"aidev-wxbot=={version}"'
    if "aidev-ai-blueking==" in pattern:
        return f'"aidev-ai-blueking=={version}"'
    raise ValueError(f"Cannot build replacement for pattern {pattern!r}")


def replace_required(text: str, pattern: str, replacement: str, path: Path) -> str:
    updated_text, replacements = re.subn(pattern, replacement, text, flags=re.MULTILINE)
    if replacements == 0:
        raise ValueError(f"No matches found for pattern {pattern!r} in {path}")
    return updated_text


def normalize_versions(versions: str | dict[str, str]) -> dict[str, str]:
    if isinstance(versions, str):
        safe_version = validate_version(versions)
        components = {component for _, _, component in VERSION_RULES}
        return {component: safe_version for component in components if component not in EXCLUDED_FROM_BULK_UPDATE}
    return {component: validate_version(version) for component, version in versions.items() if version}


def build_file_rules(
    repo_root: Path,
    versions: str | dict[str, str],
    templates: str | Sequence[str],
    allowed_paths: set[Path] | None = None,
) -> dict[Path, list[tuple[str, str]]]:
    selected_templates = parse_templates(templates)
    resolved_versions = normalize_versions(versions)
    file_rules: dict[Path, list[tuple[str, str]]] = {}
    for relative_path, pattern, component in rules_for_templates(selected_templates):
        if component not in resolved_versions:
            continue
        resolved_path = repo_root / relative_path
        if allowed_paths is not None and resolved_path not in allowed_paths:
            continue
        version = resolved_versions[component]
        replacement = replacement_for(pattern, version)
        file_rules.setdefault(resolved_path, []).append((pattern, replacement))
    return file_rules


def apply_file_rules(repo_root: Path, file_rules: dict[Path, list[tuple[str, str]]]) -> list[Path]:
    updated_files: list[Path] = []
    for path, rules in file_rules.items():
        text = path.read_text(encoding="utf-8")
        for pattern, replacement in rules:
            text = replace_required(text, pattern, replacement, path.relative_to(repo_root))
        path.write_text(text, encoding="utf-8")
        updated_files.append(path.relative_to(repo_root))
    return updated_files


def update_repo_versions(
    repo_root: Path,
    versions: str | dict[str, str],
    templates: str | Sequence[str] | None = None,
) -> list[Path]:
    selected_templates = parse_templates(templates)
    file_rules = build_file_rules(repo_root, versions, templates=selected_templates)
    adapter_version = read_adapter_version(repo_root)
    updated_files = apply_file_rules(repo_root, file_rules)
    sync_template_adapter_version(repo_root, adapter_version=adapter_version)
    updated_files.extend((ADAPTER_TEMPLATE_VERSION_REL_PATH, ADAPTER_MANIFEST_REL_PATH))
    return updated_files


def read_project_version(pyproject_path: Path) -> str:
    pyproject = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    version = pyproject.get("project", {}).get("version")
    if not version:
        raise ValueError(f"No [project].version found in {pyproject_path}")
    return version


def get_repo_sdk_versions(repo_root: Path) -> dict[str, str]:
    return {
        component: read_project_version(repo_root / relative_path)
        for component, relative_path in SOURCE_PACKAGE_VERSION_FILES.items()
    }


def sync_template_sdk_versions(
    repo_root: Path,
    templates: str | Sequence[str] | None = None,
) -> tuple[dict[str, str], list[Path]]:
    selected_templates = AVAILABLE_TEMPLATES if templates is None else parse_templates(templates)
    versions = get_repo_sdk_versions(repo_root)
    allowed_paths = {
        repo_root / path for template_name in selected_templates for path in TEMPLATE_VERSION_TARGETS[template_name]
    }
    file_rules = build_file_rules(repo_root, versions, templates=selected_templates, allowed_paths=allowed_paths)
    adapter_version = read_adapter_version(repo_root) if "remote" in selected_templates else None
    updated_files = apply_file_rules(repo_root, file_rules)
    if adapter_version is not None:
        sync_template_adapter_version(repo_root, adapter_version=adapter_version)
        updated_files.extend((ADAPTER_TEMPLATE_VERSION_REL_PATH, ADAPTER_MANIFEST_REL_PATH))
    return versions, updated_files


def read_adapter_version(repo_root: Path) -> str:
    version = read_project_version(repo_root / ADAPTER_PYPROJECT_REL_PATH)
    return validate_adapter_version(version)


def adapter_manifest(version: str) -> dict[str, object]:
    # adapter 是发行元数据目录，不参与 Cookiecutter 模板选择。旧版 remote 仍读取单行 ADAPTER_VERSION。
    return {"schema_version": 1, "default_impl": "python", "python": {"version": version}}


def _unique_manifest_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate adapter manifest field")
    return fields


def check_adapter_version_consistency(repo_root: Path) -> str:
    source_version = read_adapter_version(repo_root)
    template_version_path = repo_root / ADAPTER_TEMPLATE_VERSION_REL_PATH
    if not template_version_path.exists():
        raise ValueError(f"Missing template adapter version file: {ADAPTER_TEMPLATE_VERSION_REL_PATH.as_posix()}")
    template_version = template_version_path.read_text(encoding="utf-8").strip()
    validate_adapter_version(template_version)
    if template_version != source_version:
        raise ValueError(
            f"Adapter version mismatch: {ADAPTER_PYPROJECT_REL_PATH.as_posix()}={source_version!r}, "
            f"{ADAPTER_TEMPLATE_VERSION_REL_PATH.as_posix()}={template_version!r}"
        )
    manifest_path = repo_root / ADAPTER_MANIFEST_REL_PATH
    if not manifest_path.is_file():
        raise ValueError(f"Missing adapter manifest: {ADAPTER_MANIFEST_REL_PATH}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"), object_pairs_hook=_unique_manifest_fields)
    except ValueError as err:
        raise ValueError(f"Invalid {ADAPTER_MANIFEST_REL_PATH}: {err}") from err
    if manifest != adapter_manifest(source_version) or type(manifest["schema_version"]) is not int:
        raise ValueError(f"Invalid {ADAPTER_MANIFEST_REL_PATH}: expected Python adapter {source_version}")
    return source_version


def sync_template_adapter_version(repo_root: Path, adapter_version: str | None = None) -> tuple[str, Path]:
    source_version = (
        read_adapter_version(repo_root) if adapter_version is None else validate_adapter_version(adapter_version)
    )
    template_version_path = repo_root / ADAPTER_TEMPLATE_VERSION_REL_PATH
    template_version_path.write_text(f"{source_version}\n", encoding="utf-8")
    manifest_path = repo_root / ADAPTER_MANIFEST_REL_PATH
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(adapter_manifest(source_version), indent=2) + "\n", encoding="utf-8")
    return source_version, ADAPTER_TEMPLATE_VERSION_REL_PATH


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update repository package versions. Pass a single VERSION to set all components, or pass per-component versions."
    )
    parser.add_argument(
        "version",
        nargs="?",
        default=None,
        help="Single version for all components (e.g. 2.0.0b1). Omit when using per-component options.",
    )
    parser.add_argument("--aidev-agent-version", dest="aidev_agent_version", help="aidev-agent version")
    parser.add_argument("--aidev-bkplugin-version", dest="aidev_bkplugin_version", help="aidev-bkplugin version")
    parser.add_argument("--aidev-wxbot-version", dest="aidev_wxbot_version", help="aidev-wxbot version")
    parser.add_argument(
        "--aidev-ai-blueking-version",
        dest="aidev_ai_blueking_version",
        default=None,
        help="aidev-ai-blueking version (defaults to aidev-agent version if not set)",
    )
    parser.add_argument("--aidev-template-version", dest="aidev_template_version", help="Template project version")
    parser.add_argument(
        "--templates",
        default=None,
        help=f"Comma-separated template names to update "
        f"(available: {', '.join(AVAILABLE_TEMPLATES)}; default: {','.join(DEFAULT_TEMPLATES)}).",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root path",
    )
    parser.add_argument(
        "--sync-template-sdk-versions",
        action="store_true",
        help="Sync template SDK dependency versions from the current source package versions.",
    )
    parser.add_argument(
        "--check-adapter-version",
        action="store_true",
        help="Check that ADAPTER_VERSION and adapter/manifest.json match src/plugins/aidev_agent_adapter/pyproject.toml.",
    )
    parser.add_argument(
        "--sync-adapter-version",
        action="store_true",
        help="Sync ADAPTER_VERSION and adapter/manifest.json from src/plugins/aidev_agent_adapter/pyproject.toml.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.check_adapter_version:
        try:
            adapter_version = check_adapter_version_consistency(args.repo_root)
        except (ValueError, FileNotFoundError) as err:
            print(f"Error: {err}")
            return 1
        print(f"Adapter version consistent: {adapter_version}")
        return 0

    if args.sync_adapter_version:
        try:
            adapter_version, updated_path = sync_template_adapter_version(args.repo_root)
        except (ValueError, FileNotFoundError) as err:
            print(f"Error: {err}")
            return 1
        print(f"Synced adapter version: {adapter_version}")
        print(f"Updated 2 files:\n  {updated_path.as_posix()}\n  {ADAPTER_MANIFEST_REL_PATH.as_posix()}")
        return 0

    if args.sync_template_sdk_versions:
        try:
            selected_templates = AVAILABLE_TEMPLATES if args.templates is None else parse_templates(args.templates)
            resolved_versions, updated_files = sync_template_sdk_versions(args.repo_root, templates=selected_templates)
        except (ValueError, FileNotFoundError) as err:
            print(f"Error: {err}")
            return 1
    else:
        try:
            selected_templates = parse_templates(args.templates)
        except ValueError as err:
            print(f"Error: {err}")
            print(f"Example: make release_versions VERSION=2.0.0b1 TEMPLATES={','.join(AVAILABLE_TEMPLATES)}")
            return 1

        partial_versions = {
            "agent": args.aidev_agent_version,
            "bkplugin": args.aidev_bkplugin_version,
            "wxbot": args.aidev_wxbot_version,
            "ai_blueking": args.aidev_ai_blueking_version,
            "template": args.aidev_template_version,
        }
        explicit_versions = {component: version for component, version in partial_versions.items() if version}

        if args.version:
            try:
                merged_versions = normalize_versions(args.version)
                if explicit_versions:
                    merged_versions.update(normalize_versions(explicit_versions))
                resolved_versions = merged_versions
                updated_files = update_repo_versions(args.repo_root, merged_versions, templates=selected_templates)
            except (ValueError, FileNotFoundError) as err:
                print(f"Error: {err}")
                return 1
        else:
            if not explicit_versions:
                print("Error: set VERSION=2.0.0b1 or pass at least one per-component version")
                print(
                    f"Example: make release_versions aidev_ai_blueking_version=2.0.0rc1 TEMPLATES={','.join(AVAILABLE_TEMPLATES)} "
                    f"or make release_versions aidev_agent_version=2.0.0b1 aidev_bkplugin_version=2.0.0b2 TEMPLATES={','.join(AVAILABLE_TEMPLATES)}"
                )
                return 1

            try:
                resolved_versions = normalize_versions(explicit_versions)
                updated_files = update_repo_versions(args.repo_root, explicit_versions, templates=selected_templates)
            except (ValueError, FileNotFoundError) as err:
                print(f"Error: {err}")
                return 1
    print(f"Templates: {', '.join(selected_templates)}")
    print("Updated versions:")
    for k, v in resolved_versions.items():
        print(f"  {k}: {v}")
    print(f"Updated {len(updated_files)} files:")
    for path in updated_files:
        print(f"  {path.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
