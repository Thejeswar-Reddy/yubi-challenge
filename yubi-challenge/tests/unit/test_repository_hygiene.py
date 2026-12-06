"""Guards the mandatory Yubi repository standards (structure, pinning, word limit, sections)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
REQUIRED = ["README.md", "SUBMISSION.md", "Dockerfile", "pyproject.toml", "Makefile", ".env.example", ".gitignore",
            "src/main.py", "dashboard/app.py", "scripts/generate_sample_data.py", "scripts/run_benchmarks.py",
            "scripts/run_load_test.py", "sample_data/conversations.json", "docker-compose.yml", "requirements.txt"]
REQUIRED_DIRS = ["src/api", "src/ingestion", "src/detection", "src/evaluation", "src/monitoring", "src/database", "src/queue",
                 "src/models", "src/security", "src/utils", "tests/unit", "tests/integration", "tests/invariants",
                 "tests/adversarial", "tests/performance"]


def test_mandatory_files_and_directories_exist():
    assert [p for p in REQUIRED if not (ROOT / p).is_file()] == []
    assert [d for d in REQUIRED_DIRS if not (ROOT / d).is_dir()] == []


def test_every_dependency_is_pinned_with_exact_versions():
    for name in ("requirements.txt", "requirements-dev.txt"):
        for line in (ROOT / name).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith(("#", "-r")):
                assert re.fullmatch(r"[A-Za-z0-9_.\-]+==[0-9][A-Za-z0-9.\-]*", line), f"unpinned: {line}"


def test_pyproject_pins_match_requirements():
    pins = {l.strip() for l in (ROOT / "requirements.txt").read_text().splitlines() if "==" in l}
    text = (ROOT / "pyproject.toml").read_text()
    assert all(f'"{p}"' in text for p in pins)


def test_docker_images_are_pinned_not_latest():
    for f in ("Dockerfile", "docker-compose.yml"):
        for line in (ROOT / f).read_text().splitlines():
            if re.match(r"\s*(FROM|image:)", line):
                assert "latest" not in line and re.search(r"[:@][0-9a-z]", line), line


def test_make_run_is_the_single_entrypoint():
    mk = (ROOT / "Makefile").read_text()
    assert re.search(r"^run:", mk, re.M) and "docker compose" in mk
    assert "make run" in (ROOT / "README.md").read_text()


def test_submission_md_within_limit_and_has_all_sections():
    text = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    assert len(text.split()) <= 800, len(text.split())
    for heading in ("Problem Definition", "Solution Approach", "User Interface", "System Architecture", "Invariants",
                    "Empirical Benchmarks", "Trade-Off", "AI Assistance Audit Log"):
        assert heading.lower() in text.lower(), heading
    for field in ("Candidate Name", "Institution & Roll Identifier", "GitHub Repository Link", "Target Commit Hash"):
        assert field in text


def test_no_secrets_committed():
    secret = re.compile(r"(sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----|password\s*=\s*['\"][^'\"]{6,})")
    for path in list(ROOT.rglob("*.py")) + list(ROOT.rglob("*.yaml")) + list(ROOT.rglob("*.yml")) + [ROOT / ".env.example"]:
        if ".git" in path.parts:
            continue
        assert not secret.search(path.read_text(encoding="utf-8", errors="ignore")), path


def test_sample_data_is_deterministic():
    import json, subprocess, sys
    from scripts.generate_sample_data import generate
    on_disk = json.loads((ROOT / "sample_data" / "conversations.json").read_text(encoding="utf-8"))
    assert generate(on_disk["count"], on_disk["seed"]) == on_disk
