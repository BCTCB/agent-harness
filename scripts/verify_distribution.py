"""Verify a wheel using only its sdist's tests/data in a new external environment.

Uses the standard library; runtime dependencies are installed by pip with dependency
resolution enabled. Pass --wheelhouse for a completely offline installation.
The work directory must not exist and must be outside the source checkout.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import time
import venv
import zipfile


PROBE = r'''
import base64, hashlib, importlib.metadata as md, json, pathlib, sys, sysconfig, zipfile
import agent_harness
from agent_harness.conversation.definitions.export_schemas import check_packaged_schemas
dist = md.distribution("agent-harness")
origin = json.loads(dist.read_text("direct_url.json") or "{}")
assert not origin.get("dir_info", {}).get("editable", False)
assert sys.prefix != sys.base_prefix
assert pathlib.Path(agent_harness.__file__).resolve().is_relative_to(pathlib.Path(sysconfig.get_path("purelib")).resolve())
assert not (pathlib.Path.cwd() / "src").exists()
assert not any(pathlib.Path(p or ".").resolve() == pathlib.Path.cwd() for p in sys.path)
checked = []
with zipfile.ZipFile(sys.argv[1]) as wheel:
    expected = {name for name in wheel.namelist() if not name.endswith(("/", ".dist-info/RECORD"))}
    recorded = {str(item): item for item in dist.files or [] if str(item) in expected}
    assert set(recorded) == expected
    for name, item in recorded.items():
        content = pathlib.Path(dist.locate_file(item)).read_bytes()
        assert content == wheel.read(name), name
        assert item.hash is not None and item.hash.mode == "sha256", name
        digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()
        assert digest == item.hash.value, name
        checked.append(name)
assert len(check_packaged_schemas()) == 2
assert {(e.name, e.value) for e in dist.entry_points if e.group == "console_scripts"} == {
    ("agent-harness", "agent_harness.cli.commands:main"),
    ("agent-harness-studio", "agent_harness.studio.__main__:main"),
}
print(json.dumps({"version": dist.version, "python": sys.version, "import_path": agent_harness.__file__,
    "sys_path": sys.path, "verified_files": sorted(checked), "editable": False,
    "dependencies": {d.metadata["Name"]: d.version for d in md.distributions()}}, indent=2))
'''


PERSISTENCE = r'''
import asyncio, io, json, pathlib, sys
from agent_harness.cli.commands import main
from agent_harness.conversation import RuntimeServices, SQLiteSessionStore
mode, definition, data, session_id = sys.argv[1:]
class Model:
    def __init__(self):
        self.requests = []
    async def generate(self, instruction, payload, *, schema=None):
        self.requests.append(payload)
        if mode == "restore":
            assert payload["history"] == [{"user": "synthetic first", "assistant": "saved reply"}]
        else:
            assert not payload.get("history")
        return json.dumps({"action": "reply", "content": "restored reply" if mode == "restore" else "saved reply"})
model = Model()
out, err = io.StringIO(), io.StringIO()
args = ["chat", "--session", session_id, "--data-dir", data] if mode == "restore" else [
    "run", "--definition", definition, "--message", "synthetic first", "--json", "--data-dir", data]
code = main(args, stdin=io.StringIO("synthetic second\n/exit\n"), stdout=out, stderr=err,
            runtime_services=RuntimeServices({"default": model}))
assert code == 0, err.getvalue()
assert len(model.requests) == 1
if mode == "seed":
    result = json.loads(out.getvalue())["result"]
    assert result["status"] == "completed" and result["reply"] == "saved reply"
    print(json.dumps(result))
else:
    assert out.getvalue().strip() == "restored reply"
    async def check():
        async with SQLiteSessionStore(pathlib.Path(data) / "conversations.sqlite3") as store:
            session = await store.get_session(session_id)
            turns = await store.list_turns(session_id)
            assert session.closed and len(turns) == 2
            assert [t.reply for t in turns] == ["saved reply", "restored reply"]
            assert all(t.status == "completed" for t in turns)
            return {"session_id": session_id, "turn_id": turns[-1].turn_id,
                    "content_hash": session.team.content_hash, "turns": len(turns), "closed": session.closed}
    print(json.dumps(asyncio.run(check())))
'''


def verify(wheel, sdist, work, wheelhouse=None):
    source = Path(__file__).resolve().parents[1]
    if work.exists() or work.is_relative_to(source):
        raise ValueError("Use a new work directory outside the source checkout")
    work.mkdir(parents=True)
    run_dir, logs = work / "run", work / "logs"
    run_dir.mkdir()
    logs.mkdir()
    report = {"wheel": str(wheel), "sdist": str(sdist), "work_dir": str(work), "checks": []}
    report["artifacts"] = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in (wheel, sdist)}
    env = {key: value for key, value in os.environ.items()
           if key not in {"PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "GEMINI_API_KEY", "DEEPSEEK_API_KEY"}
           and not key.startswith("LANGFUSE_")}
    env.update(LANGFUSE_TRACING_ENABLED="false", AGENT_HARNESS_CAPTURE_CONTENT="false",
               PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1",
               PIP_CACHE_DIR=str(work / "cache"), TMPDIR=str(work / "tmp"))
    (work / "tmp").mkdir()

    def execute(label, command):
        started = time.monotonic()
        result = subprocess.run([str(arg) for arg in command], cwd=run_dir, env=env,
                                capture_output=True, text=True, timeout=180)
        (logs / (label + ".stdout.log")).write_text(result.stdout, encoding="utf-8")
        (logs / (label + ".stderr.log")).write_text(result.stderr, encoding="utf-8")
        report["checks"].append({"name": label, "command": [str(arg) for arg in command],
                                  "returncode": result.returncode, "seconds": time.monotonic() - started})
        (work / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        if result.returncode:
            raise RuntimeError(f"{label} failed ({result.returncode}); see {logs}")
        return result

    with tarfile.open(sdist, "r:gz") as archive, zipfile.ZipFile(wheel) as package:
        members = {}
        roots = set()
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or member.issym() or member.islnk():
                raise ValueError("Unsafe source archive member")
            roots.add(path.parts[0])
            if member.isfile():
                members[str(PurePosixPath(*path.parts[1:]))] = member
        if len(roots) != 1:
            raise ValueError("Source archive must have one root")
        required = {"README.md", "TEST_REPORT.md", "MANIFEST.in", "pyproject.toml", "schemas/agent.schema.json",
                    "schemas/team.schema.json", "tests/test_acceptance.py", "tests/test_distribution.py",
                    "tests/fixtures/input_review_cases.json", "examples/minimal.py", "examples/offline_demo.py",
                    "docs/IMPLEMENTATION_STATUS.md", "docs/DEFINITION_SPECS.md", "docs/PACKAGING.md",
                    "scripts/verify_distribution.py", "scripts/build_studio_web.py",
                    "studio-web/index.html", "studio-web/styles.css", "studio-web/src/app.js",
                    "studio-web/src/api/studio-api.js", "studio-web/src/state/store.js",
                    "src/agent_harness/studio/migrations/002_review.sql", "src/agent_harness/workflow/review.py",
                    "src/agent_harness/studio/migrations/003_reliability.sql", "src/agent_harness/studio/transport.py",
                    "studio-web/src/api/run-events.js", "tests/test_studio_reliability.py", "docs/studio/JOBS_AND_RELIABILITY.md",
                    "examples/workflow_review_demo.py", "docs/studio/WORKFLOW_REVIEW.md"}
        for pack, roles in (("health", ("host", "advisor", "reviewer")), ("learning", ("tutor", "checker"))):
            prefix = f"examples/definitions/{pack}/"
            required.update(prefix + name for name in ("team.json", "demo.json"))
            required.update(prefix + f"agents/{role}.agent.json" for role in roles)
            required.update(prefix + f"prompts/{role}.md" for role in roles)
        if not required.issubset(members):
            raise ValueError("Incomplete source archive: " + str(sorted(required - members.keys())))
        modules = {name[4:] for name in members if name.startswith("src/agent_harness/") and name.endswith((".py", ".json", ".sql", ".html", ".css", ".js"))}
        installed = {name for name in package.namelist() if name.startswith("agent_harness/") and not name.endswith("/")}
        if modules != installed:
            raise ValueError("Wheel modules/resources differ from the source archive")
        for name in modules:
            with archive.extractfile(members["src/" + name]) as stream:
                if stream.read() != package.read(name):
                    raise ValueError("Wheel/source mismatch: " + name)
        for name, member in members.items():
            if name in {"README.md", "TEST_REPORT.md", "MANIFEST.in", "pyproject.toml"} or name.split("/")[0] in {
                    "tests", "examples", "schemas", "docs", "scripts"}:
                destination = run_dir / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as stream, destination.open("wb") as output:
                    shutil.copyfileobj(stream, output)
        report["sdist_files"] = sorted(members)
        report["wheel_package_files"] = sorted(modules)
    copied_wheel = work / wheel.name
    shutil.copyfile(wheel, copied_wheel)
    environment = work / "venv"
    venv.create(environment, with_pip=True, system_site_packages=False)
    bin_dir = environment / ("Scripts" if os.name == "nt" else "bin")
    python = bin_dir / ("python.exe" if os.name == "nt" else "python")
    cli = bin_dir / ("agent-harness.exe" if os.name == "nt" else "agent-harness")
    install = [python, "-I", "-m", "pip", "install", "--no-cache-dir"]
    if wheelhouse:
        install.extend(["--no-index", "--find-links", wheelhouse])
    execute("install", [*install, str(copied_wheel) + "[studio]"])
    report["installed_extras"] = ["studio"]
    probe = execute("isolated-import-and-integrity", [python, "-I", "-c", PROBE, copied_wheel])
    report["installed"] = json.loads(probe.stdout)
    execute("pip-check", [python, "-I", "-m", "pip", "check"])
    suite = execute("full-tests", [python, "-W", "error::ResourceWarning", "-I", "-m", "unittest", "discover", "-s", "tests", "-q"])
    count = re.search(r"Ran (\d+) tests? in", suite.stderr)
    if not count or not re.search(r"\nOK(?: \(skipped=\d+\))?\s*$", suite.stderr):
        raise RuntimeError("Test runner did not report a complete successful suite")
    report["test_count"] = int(count.group(1))
    skipped = re.search(r"OK \(skipped=(\d+)\)", suite.stderr)
    report["skipped_tests"] = int(skipped.group(1)) if skipped else 0
    execute("minimal", [python, "-I", "examples/minimal.py"])
    execute("offline-demo", [python, "-I", "examples/offline_demo.py"])
    execute("schema-public", [python, "-I", "-m", "agent_harness.conversation.definitions.export_schemas", "--output", "schemas", "--check"])
    execute("schema-packaged", [python, "-I", "-m", "agent_harness.conversation.definitions.export_schemas", "--check-packaged"])
    execute("console-help", [cli, "--help"])
    execute("module-help", [python, "-I", "-m", "agent_harness.cli", "--help"])
    for pack, calls in (("health", 9), ("learning", 7)):
        definition = f"examples/definitions/{pack}/team.json"
        for command in ("validate", "inspect", "demo", "evaluate"):
            result = execute(pack + "-" + command, [cli, command, "--definition", definition, "--json"])
            envelope = json.loads(result.stdout)
            if envelope["ok"] is not True:
                raise RuntimeError("CLI returned an unsuccessful envelope")
            if command in {"demo", "evaluate"}:
                evaluation = envelope["result"]
                if (evaluation["model_calls"] != calls or evaluation["mode"] != "scripted" or not evaluation["passed"]
                        or len(evaluation["cases"]) != 4
                        or any(case["semantic_status"] != "not_evaluated" for case in evaluation["cases"])):
                    raise RuntimeError("Unexpected experiment result")
        copied = work / (pack + "-restore-definition")
        shutil.copytree(run_dir / "examples/definitions" / pack, copied)
        data = work / (pack + "-data")
        seeded = execute(pack + "-save", [python, "-I", "-c", PERSISTENCE, "seed", copied / "team.json", data, "unused"])
        session_id = json.loads(seeded.stdout)["session_id"]
        shutil.rmtree(copied)
        restored = execute(pack + "-restore", [python, "-I", "-c", PERSISTENCE, "restore", "deleted", data, session_id])
        saved = json.loads(restored.stdout)
        execute(pack + "-sessions", [cli, "sessions", "list", "--data-dir", data, "--json"])
        execute(pack + "-export", [cli, "sessions", "export", session_id, "--data-dir", data])
        execute(pack + "-run-show", [cli, "runs", "show", saved["turn_id"], "--data-dir", data])
        report[pack + "_restore"] = saved
    report["passed"] = True
    (work / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--sdist", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path)
    args = parser.parse_args()
    report = verify(args.wheel.resolve(), args.sdist.resolve(), args.work_dir.resolve(),
                    args.wheelhouse.resolve() if args.wheelhouse else None)
    print(json.dumps({"passed": report["passed"], "tests": report["test_count"],
                      "import_path": report["installed"]["import_path"],
                      "report": str(args.work_dir.resolve() / "report.json")}, indent=2))


if __name__ == "__main__":
    main()
