#!/usr/bin/env python3
"""aitest: generate pytest tests for a Python file, run them, explain failures."""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

MODEL = os.environ.get("OPENROUTER_MODEL", "meta/muse-ember-1.1:free")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Distilled ponytail rules injected into prompts so generated tests and fixes stay minimal.
PONYTAIL_TEST_RULES = """- Follow ponytail (lazy senior dev) discipline: write the fewest tests (at most 6) that cover normal behavior plus real edge cases (empty, zero, boundaries, trust-boundary errors).
- Keep tests direct: no helper wrappers, extra fixtures, or boilerplate nobody asked for."""

PONYTAIL_FIX_RULES = "d""- For code bugs, propose the smallest complete root-cause fix (ponytail rules): reuse stdlib/existing code, add no unrequested abstractions, and never cut validation or error handling."""


def _load_api_key(name="OPENROUTER_API_KEY"):
    if val := os.environ.get(name):
        return val
    # Check CWD and parent dirs so running outside VS Code finds .env, including quoted keys.
    seen = set()
    for base in [Path.cwd(), *Path(__file__).resolve().parents]:
        env_file = base / ".env"
        if env_file in seen or not env_file.is_file():
            continue
        seen.add(env_file)
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip().removeprefix("export ").strip().strip("\"'")
            if k == name:
                return v.strip().strip("\"'")
    return ""


def make_llm(model=MODEL):
    api_key = _load_api_key("OPENROUTER_API_KEY")
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")

    def ask(prompt):
        body = json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
        }).encode("utf-8")
        req = urllib.request.Request(
            OPENROUTER_URL,
            data=body,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"OpenRouter API error {exc.code}: {err}") from exc
        if not data.get("choices"):
            raise RuntimeError(f"Unexpected OpenRouter response: {data}")
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise RuntimeError("LLM response was cut off")
        content = choice["message"]["content"]
        if isinstance(content, list):
            return "".join(b.get("text", "") for b in content if isinstance(b, dict))
        return content or ""

    return ask


def read_functions(path):
    source = Path(path).read_text(encoding="utf-8")
    found = []

    def visit(nodes, prefix=""):
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                found.append({
                    "name": f"{prefix}{node.name}",
                    "signature": f"{node.name}({ast.unparse(node.args)})",
                    "docstring": ast.get_docstring(node) or "",
                    "source": ast.get_source_segment(source, node) or "",
                })

    visit(ast.parse(source).body)
    return [f for f in found if not f["name"].split(".")[-1].startswith("__")]


def strip_fences(text):
    m = re.search(r"```(?:[a-zA-Z0-9_-]+)?\s*\n(.*?)```", text, re.DOTALL)
    return (m.group(1) if m else text).strip()


def generate_test(func, path, llm, module_source=None):
    target = Path(path).resolve()
    module = target.stem
    source = module_source if module_source is not None else target.read_text(encoding="utf-8")
    prompt = f"""Write pytest tests for the function `{func['name']}` in module `{module}` (file {target}).

Signature: {func['signature']}
Docstring: {func['docstring'] or '(none)'}

Full module, for context:
{source}

Rules:
- Import from `{module}`. Only use names that exist in the module above.
- Work out expected values from the docstring and the function's name, NOT from what
  the code currently does. The code may have bugs.
{PONYTAIL_TEST_RULES}
- No network access, no user input, no files outside pytest's tmp_path.
- Reply with Python code only."""
    code = strip_fences(llm(prompt))
    header = f"import sys\nsys.path.insert(0, {str(target.parent)!r})\n\n"
    return header + code


def run_tests(test_file, timeout=30):
    test_file = Path(test_file).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        xml = Path(tmp, "result.xml")
        cmd = [sys.executable, "-m", "pytest", str(test_file), "-q",
               "-p", "no:cacheprovider", f"--junitxml={xml}"]
        env = {k: v for k, v in os.environ.items()
               if not k.upper().endswith(("_API_KEY", "_TOKEN", "_SECRET"))}
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        try:
            proc = subprocess.run(cmd, cwd=tmp, env=env, timeout=timeout,
                                  capture_output=True, text=True, errors="replace")
        except subprocess.TimeoutExpired:
            return [{"name": test_file.stem, "passed": False,
                     "error": f"Timed out after {timeout}s"}]
        results = []
        if xml.exists():
            for case in ET.parse(xml).iter("testcase"):
                if case.find("skipped") is not None:
                    continue
                bad = [c for c in case if c.tag in ("failure", "error")]
                error = "\n".join(f"{c.get('message', '')}\n{c.text or ''}" for c in bad)
                results.append({"name": case.get("name"), "passed": not bad,
                                "error": error[-3000:]})
        if not results:
            results.append({"name": test_file.stem, "passed": False,
                            "error": ("No tests ran\n" + proc.stdout + proc.stderr)[-3000:]})
        return results


def analyze(func, test_code, result, llm):
    prompt = f"""A generated test failed. Decide who is wrong. The test may well be wrong:
check its expected value yourself, step by step, against the docstring and name.
{PONYTAIL_FIX_RULES}

Function:
{func['source']}

Test file:
{test_code}

Failing test: {result['name']}
Error:
{result['error']}

Reply with JSON only:
{{"label": "code bug" | "test bug", "reason": "...", "fix": "..."}}"""
    raw = strip_fences(llm(prompt))
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, dict) and "label" in parsed:
            return parsed
    except json.JSONDecodeError:
        pass
    return {"label": "unknown", "reason": raw, "fix": ""}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Generate and run pytest tests for a Python file.")
    parser.add_argument("file", help="Path to the Python file to test")
    parser.add_argument("--model", default=MODEL, help=f"OpenRouter model (default: {MODEL})")
    parser.add_argument("--timeout", type=int, default=30, help="Pytest timeout in seconds")
    args = parser.parse_args(argv)

    target = Path(args.file)
    if not target.is_file():
        parser.error(f"File not found: {target}")

    funcs = read_functions(target)
    if not funcs:
        print(f"No testable functions found in {target}")
        return 0

    source = target.read_text(encoding="utf-8")
    llm = make_llm(args.model)
    failed = False

    with tempfile.TemporaryDirectory() as tmp:
        for i, func in enumerate(funcs):
            test_code = generate_test(func, target, llm, module_source=source)
            safe_name = re.sub(r"[^a-zA-Z0-9_]+", "_", func["name"]).strip("_")
            test_path = Path(tmp, f"test_{i}_{safe_name}.py")
            test_path.write_text(test_code, encoding="utf-8")
            for res in run_tests(test_path, args.timeout):
                status = "PASS" if res["passed"] else "FAIL"
                print(f"[{status}] {func['name']} :: {res['name']}")
                if not res["passed"]:
                    failed = True
                    info = analyze(func, test_code, res, llm)
                    print(f"  -> {info.get('label', 'unknown')}: {info.get('reason', '')}")
                    if info.get("fix"):
                        print(f"     fix: {info['fix']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
