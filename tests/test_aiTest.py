import os
from pathlib import Path

from tyc import aiTest


def test_strip_fences_multiline_and_prose():
    raw = "Here are the tests:\n```python\ndef test_ok():\n    assert 1 + 1 == 2\n```\nDone."
    assert aiTest.strip_fences(raw) == "def test_ok():\n    assert 1 + 1 == 2"
    assert aiTest.strip_fences("  assert True  ") == "assert True"


def test_read_functions_skips_dunders(tmp_path):
    src = tmp_path / "mod.py"
    src.write_text(
        "def add(a, b):\n    '''Sum.'''\n    return a + b\n\n"
        "class Box:\n    def __init__(self, x): self.x = x\n    def get(self): return self.x\n",
        encoding="utf-8",
    )
    names = [f["name"] for f in aiTest.read_functions(src)]
    assert names == ["add", "Box.get"]


def test_load_api_key_handles_quoted_env_key(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text('"OPENROUTER_API_KEY" = "sk-test-123"\n', encoding="utf-8")
    assert aiTest._load_api_key("OPENROUTER_API_KEY") == "sk-test-123"


def test_generate_test_injects_ponytail_and_resolves_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    mod = tmp_path / "calc.py"
    mod.write_text("def double(n):\n    '''Return 2*n.'''\n    return n * 2\n", encoding="utf-8")
    func = aiTest.read_functions(mod)[0]
    prompts = []

    def fake_llm(prompt):
        prompts.append(prompt)
        return "```python\nfrom calc import double\ndef test_double(): assert double(0) == 0\n```"

    code = aiTest.generate_test(func, Path("calc.py"), fake_llm)
    assert "ponytail" in prompts[0].lower()
    assert repr(str(tmp_path.resolve())) in code
    assert "def test_double():" in code


def test_run_tests_parses_results_and_hides_api_key(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret-should-not-leak")
    test_file = tmp_path / "test_sample.py"
    test_file.write_text(
        "import os\n"
        "def test_pass(): assert 'OPENROUTER_API_KEY' not in os.environ\n"
        "def test_fail(): assert 1 == 2\n",
        encoding="utf-8",
    )
    results = {r["name"]: r for r in aiTest.run_tests(test_file)}
    assert results["test_pass"]["passed"] is True
    assert results["test_fail"]["passed"] is False
    assert "AssertionError" in results["test_fail"]["error"] or "1 == 2" in results["test_fail"]["error"]


def test_analyze_parses_json_and_handles_invalid():
    func = {"source": "def f(): return 1"}
    res = {"name": "test_f", "error": "assert 1 == 2"}
    good = aiTest.analyze(func, "def test_f(): assert f() == 2", res,
                          lambda p: '```json\n{"label": "test bug", "reason": "wrong expected", "fix": ""}\n```')
    assert good["label"] == "test bug"

    bad = aiTest.analyze(func, "def test_f(): pass", res, lambda p: "not json")
    assert bad["label"] == "unknown"


def test_main_end_to_end_with_mocked_llm(tmp_path, monkeypatch):
    mod = tmp_path / "sample.py"
    mod.write_text("def inc(x):\n    '''Add 1.'''\n    return x + 1\n", encoding="utf-8")

    monkeypatch.setattr(aiTest, "make_llm", lambda model: (
        lambda p: "from sample import inc\ndef test_inc(): assert inc(0) == 1\n"
    ))
    assert aiTest.main([str(mod)]) == 0

    monkeypatch.setattr(aiTest, "make_llm", lambda model: (
        lambda p: '{"label": "code bug", "reason": "off by one", "fix": "return x + 1"}'
        if "A generated test failed" in p
        else "from sample import inc\ndef test_inc(): assert inc(0) == 2\n"
    ))
    assert aiTest.main([str(mod)]) == 1


def test_make_llm_parses_response_and_truncation(monkeypatch):
    import json
    import urllib.request

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-test")

    class FakeResp:
        def __init__(self, payload):
            self._body = json.dumps(payload).encode("utf-8")
        def read(self): return self._body
        def __enter__(self): return self
        def __exit__(self, *a): return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=120: FakeResp({
        "choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]
    }))
    assert aiTest.make_llm("m")("hi") == "ok"

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=120: FakeResp({
        "choices": [{"finish_reason": "length", "message": {"content": "cut"}}]
    }))
    try:
        aiTest.make_llm("m")("hi")
        assert False, "expected RuntimeError"
    except RuntimeError as exc:
        assert "cut off" in str(exc)


def test_verify_llm_sample(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "samples"))
    import verify_llm

    monkeypatch.setattr(verify_llm, "make_llm", lambda m: (lambda p: "OK"))
    assert verify_llm.main(["--model", "test-model"]) == 0

    monkeypatch.setattr(verify_llm, "make_llm", lambda m: (lambda p: "something else"))
    assert verify_llm.main(["--model", "test-model"]) == 1
