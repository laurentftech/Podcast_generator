"""Checks that the JavaScript embedded in the web page can be parsed."""
import re
import shutil
import subprocess

import pytest


@pytest.mark.skipif(not shutil.which("node"), reason="Node.js not installed")
@pytest.mark.parametrize("demo_available", [True, False])
def test_page_javascript_is_valid(demo_available, tmp_path):
    import app as flask_app
    from flask import render_template

    with flask_app.app.test_request_context():
        html = render_template("index.html", demo_available=demo_available,
                               default_instruction="", default_script="")
    scripts = re.findall(r"<script[^>]*>(.*?)</script[^>]*>", html, re.S | re.I)
    assert any(script.strip() for script in scripts)
    for i, script in enumerate(scripts):
        path = tmp_path / f"script{i}.js"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
