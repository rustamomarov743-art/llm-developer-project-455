"""Выпуск версии модельного слоя: тег ставится только на зелёном прогоне.

    python -m scripts.release v0.1 --notes "облачный baseline"
    python -m scripts.release v0.2 --local --launch-args="--threads 8" --notes "Qwen3-8B Q4_K_M, iter 3"

Required check без CI: release проверяет чистый git (кроме runs/) и зелёный
runs/last на текущем rev — красный прогон блокирует выпуск. Каталог прогона
runs/<дата_метка> уходит в коммит выпуска вместе с versions.json, поэтому
выпуск сдвигает HEAD и следующей версии нужен новый прогон. Локальную версию
подтверждает только прогон, в котором отвечала локаль: она голова пула или
её выбирает router. Для локальных версий
считается sha256 GGUF (путь — LLM_LOCAL_MODEL_PATH) и запоминается
команда запуска. Локальные версии прогоняют smoke-батарею после подъёма
(check_version.py), облачные — включаются в пул как baseline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from core import config  # noqa: E402,F401  — загружает .env, как у бэкенда
VERSIONS_FILE = ROOT / "versions.json"
RUNS_LAST = ROOT / "runs" / "last"


def git_rev() -> str:
    try:
        out = subprocess.run(["git", "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, cwd=ROOT, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "nogit"  # в контейнере проверки git нет
    return out.stdout.strip() or "nogit"


def git_dirty() -> bool:
    """Незакоммиченные изменения вне runs/: прогоны коммитятся вместе с выпуском."""
    out = subprocess.run(["git", "status", "--porcelain", "--", ".", ":(exclude)runs"],
                         capture_output=True, text=True, cwd=ROOT)
    return bool(out.stdout.strip())


def run_of_last() -> str:
    """Каталог прогона, копией которого служит runs/last: runs/<дата_метка>."""
    try:
        name = json.loads((RUNS_LAST / "manifest.json").read_text(encoding="utf-8")).get("run", "")
    except (OSError, ValueError):
        return ""
    return f"runs/{name}" if name and (ROOT / "runs" / name).is_dir() else ""


def run_is_green_and_current() -> tuple[bool, str]:
    """runs/last зелёный и снят на текущем git rev?"""
    try:
        manifest = json.loads((RUNS_LAST / "manifest.json").read_text(encoding="utf-8"))
        payload = json.loads((RUNS_LAST / "metrics.json").read_text(encoding="utf-8"))
        metrics = payload["metrics"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        return False, f"runs/last не читается или неполон ({error}) — перезапустите батарею: make eval"

    current_rev = git_rev()
    run_rev = manifest.get("git_rev", "")
    if run_rev != current_rev:
        return False, f"прогон снят на {run_rev or '?'}, текущий rev {current_rev} — перезапустите make eval"
    if "outcome_pass" not in metrics:
        return False, "в metrics нет outcome_pass — перезапустите полную батарею: make eval"

    from evals.gate import check_thresholds

    verdict = check_thresholds(RUNS_LAST, source_rev=current_rev)
    if verdict["verdict"] != "pass":
        details = "; ".join(verdict["lines"])
        return False, f"гейт не зелёный ({verdict['verdict']}): {details}"
    return True, f"гейт зелёный: outcome_pass={metrics['outcome_pass']}"


def local_run_problem() -> str:
    """Пусто, если runs/last снят там, где отвечала локаль; иначе причина отказа."""
    try:
        manifest = json.loads((RUNS_LAST / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "runs/last/manifest.json не читается — перезапустите батарею: make eval"
    head = (manifest.get("provider") or {}).get("name", "")
    routing = (manifest.get("inference") or {}).get("routing_mode", "off")
    if head == "local" or routing in ("rule", "prompt"):
        return ""
    return (f"прогон снят с головой пула «{head or '?'}» без router: локальную версию подтверждает "
            "прогон локальной модели — LLM_PROVIDER_ORDER=local,cloud в .env, перезапуск api, make eval")


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", help="например v0.2")
    parser.add_argument("--local", action="store_true", help="локальная модель (GGUF + launch)")
    parser.add_argument("--status", default="candidate", help="baseline | candidate | stable")
    parser.add_argument("--notes", default="")
    parser.add_argument("--launch-args", default="",
                        help='флаги стека сверх базовых, одной строкой: --launch-args="--threads 8"')
    args = parser.parse_args()

    ok, why = run_is_green_and_current()
    print(why)
    if not ok:
        print("выпуск блокирован гейтом: тег не ставится")
        raise SystemExit(1)
    if git_dirty():
        print("git dirty: закоммитьте изменения — версия фиксирует rev")
        raise SystemExit(1)
    run = run_of_last()
    if not run:
        print("в runs/last/manifest.json нет каталога прогона — перезапустите батарею: make eval")
        raise SystemExit(1)
    if args.local and (problem := local_run_problem()):
        print(problem)
        raise SystemExit(1)

    data = json.loads(VERSIONS_FILE.read_text(encoding="utf-8"))
    release: dict = {
        "date": datetime.now().isoformat(timespec="seconds"),
        "git_rev": git_rev(),
        "run": run,
        "status": args.status,
        "notes": args.notes,
    }

    if args.local:
        model_path = os.environ.get("LLM_LOCAL_MODEL_PATH", "")
        if not model_path or not Path(model_path).exists():
            print("LLM_LOCAL_MODEL_PATH не задан или файла нет — sha256 не посчитать")
            raise SystemExit(1)
        path = Path(model_path)
        digest = sha256_of(path)
        key = os.environ.get("LLM_LOCAL_MODEL", "local")
        data.setdefault("models", {})[key] = {
            "file": path.name,
            "sha256": digest,
            "bytes": path.stat().st_size,
            "path": str(path),
        }
        release["model"] = key
        release["launch"] = {
            "cmd": "llama-server",
            "args": shlex.split(args.launch_args),
            "note": "args — флаги стека сверх базовых из scripts/launch_local.py (--launch-args)",
        }
        release["provider"] = {"name": "local", "model": os.environ.get("LLM_LOCAL_MODEL", "")}
    else:
        release["model"] = "cloud-baseline"
        release["provider"] = {
            "name": "cloud",
            "model": os.environ.get("LLM_CLOUD_MODEL", ""),
        }

    data["releases"][args.version] = release
    data["current"] = args.version
    VERSIONS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # Прогон-доказательство входит в коммит выпуска вместе с versions.json.
    subprocess.run(["git", "add", str(VERSIONS_FILE.relative_to(ROOT)), run], cwd=ROOT)
    commit = subprocess.run(
        ["git", "commit", "-m", f"release {args.version}: {args.notes or release['model']}"],
        capture_output=True, text=True, cwd=ROOT,
    )
    if commit.returncode == 0:
        subprocess.run(["git", "tag", args.version], cwd=ROOT)
        print(f"выпущено {args.version}: тег поставлен, current обновлён")
    else:
        print(f"versions.json записан, но коммит не создан: {commit.stderr.strip()[:120]}")
        print(f"тег поставьте вручную: git tag {args.version}")
    raise SystemExit(0)


if __name__ == "__main__":
    main()
