#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Post-generation hook for template/remote: update pyproject.toml project name."""

import os
import re


def update_pyproject_toml():
    project_dir = os.getcwd()
    project_name = os.path.basename(project_dir)
    pyproject_path = os.path.join(project_dir, "pyproject.toml")
    if not os.path.exists(pyproject_path):
        return
    with open(pyproject_path, "r", encoding="utf-8") as f:
        content = f.read()
    pattern = r'name\s*=\s*"ai-plugin"'
    if re.search(pattern, content):
        content = re.sub(pattern, f'name = "{project_name}"', content)
        with open(pyproject_path, "w", encoding="utf-8") as f:
            f.write(content)


if __name__ == "__main__":
    update_pyproject_toml()
