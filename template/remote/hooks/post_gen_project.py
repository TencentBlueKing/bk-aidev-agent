#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Post-generation hook for template/remote: update pyproject.toml project name."""

import json
import os
import re

_SAFE_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def update_pyproject_toml():
    project_dir = os.getcwd()
    project_name = os.path.basename(project_dir)
    if not _SAFE_PROJECT_NAME_RE.fullmatch(project_name):
        raise ValueError(f"Invalid project_name: {project_name!r}")
    pyproject_path = os.path.join(project_dir, "pyproject.toml")
    if not os.path.exists(pyproject_path):
        return
    with open(pyproject_path, "r", encoding="utf-8") as f:
        content = f.read()
    pattern = r'name\s*=\s*"ai-plugin"'
    if re.search(pattern, content):
        replacement = f"name = {json.dumps(project_name)}"
        content = re.sub(pattern, lambda _match: replacement, content, count=1)
        with open(pyproject_path, "w", encoding="utf-8") as f:
            f.write(content)


if __name__ == "__main__":
    update_pyproject_toml()
