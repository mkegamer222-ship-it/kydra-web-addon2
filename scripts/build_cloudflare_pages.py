#!/usr/bin/env python3
"""Build Cloudflare Pages' static home page and assets from the Flask source."""
from __future__ import annotations

import ast
import html
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "app" / "templates" / "index.html"
STATIC = ROOT / "app" / "static"
REGISTRY = ROOT / "app" / "providers" / "registry.py"
PAGES_HEADERS = ROOT / "cloudflare" / "pages" / "_headers"
OUTPUT = ROOT / "cloudflare" / "pages" / "public"

STATIC_URL = re.compile(
    r"\{\{\s*url_for\(\s*['\"]static['\"]\s*,\s*"
    r"filename=['\"]([^'\"]+)['\"]\s*\)\s*\}\}"
)


def source_info() -> tuple[int, list[str]]:
    """Read the static registry with AST; do not import providers during build."""
    registry = ast.parse(REGISTRY.read_text(encoding="utf-8"))
    imported_classes: dict[str, tuple[str, str]] = {}
    for node in registry.body:
        if not isinstance(node, ast.ImportFrom) or node.level != 1:
            continue
        if not node.module or not node.module.endswith(".adapter"):
            continue
        provider = node.module.split(".", 1)[0]
        for alias in node.names:
            imported_classes[alias.asname or alias.name] = (provider, alias.name)

    function = next(
        (node for node in registry.body
         if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
         and node.name == "get_sources"),
        None,
    )
    returned = next(
        (node.value for node in function.body
         if isinstance(node, ast.Return) and isinstance(node.value, ast.List)),
        None,
    ) if function else None
    if returned is None:
        raise ValueError("get_sources() precisa retornar uma lista literal para gerar a home estática")

    names: list[str] = []
    for item in returned.elts:
        if not isinstance(item, ast.Call) or not isinstance(item.func, ast.Name):
            raise ValueError("A lista de fontes precisa conter chamadas simples de classe")
        class_info = imported_classes.get(item.func.id)
        if class_info is None:
            raise ValueError(f"Classe de fonte não encontrada no registry: {item.func.id}")
        provider, class_name = class_info
        source_file = ROOT / "app" / "providers" / provider / "adapter.py"
        source_module = ast.parse(source_file.read_text(encoding="utf-8"))
        source_class = next(
            (node for node in source_module.body
             if isinstance(node, ast.ClassDef) and node.name == class_name),
            None,
        )
        if source_class is None:
            raise ValueError(f"Classe {class_name} não encontrada em {source_file}")
        for statement in source_class.body:
            if isinstance(statement, ast.Assign):
                targets = statement.targets
                value = statement.value
            elif isinstance(statement, ast.AnnAssign):
                targets = [statement.target]
                value = statement.value
            else:
                continue
            if any(isinstance(target, ast.Name) and target.id == "display_name"
                   for target in targets):
                try:
                    name = ast.literal_eval(value)
                except (ValueError, TypeError):
                    break
                if isinstance(name, str) and name:
                    names.append(name)
                break
    return len(returned.elts), names


def render_index() -> str:
    source_count, source_names = source_info()
    page = TEMPLATE.read_text(encoding="utf-8")
    page = STATIC_URL.sub(lambda match: f"/static/{match.group(1)}", page)
    page = page.replace("{{ '%02d' | format(source_count) }}", f"{source_count:02d}")
    page = page.replace("{{ source_names | join(' · ' ) }}",
                        html.escape(" · ".join(source_names), quote=False))
    page = page.replace("{% if source_names %}", "").replace("{% endif %}", "")
    # home.js fills this with the deployed Pages/Worker origin on page load.
    page = page.replace("{{ request.url_root }}manifest.json", "/manifest.json")
    if "{{" in page or "{%" in page:
        raise ValueError("O template ainda contém uma expressão Jinja sem tratamento")
    return page


def build() -> Path:
    if OUTPUT.exists():
        shutil.rmtree(OUTPUT)
    OUTPUT.mkdir(parents=True)
    shutil.copytree(STATIC, OUTPUT / "static")
    shutil.copyfile(PAGES_HEADERS, OUTPUT / "_headers")
    (OUTPUT / "index.html").write_text(render_index(), encoding="utf-8")
    return OUTPUT


if __name__ == "__main__":
    output = build()
    print(f"Cloudflare Pages criado em {output.relative_to(ROOT)}")
