# -*- coding: utf-8 -*-
"""Novel Forge 卷定稿拼装总门（零模型额度）：合并附录分片 → assemble_volume → check_fidelity。"""
import argparse
import glob
import io
import json
import os
import subprocess
import sys
from pathlib import Path

ENGINE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ENGINE_DIR))
from config_loader import load_config  # noqa: E402


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Novel Forge 卷定稿拼装与章位表对照")
    ap.add_argument("--project", default=None)
    ap.add_argument("--volume", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cfg = load_config(a.project)
    n = a.volume
    parts = cfg.volume_work_dir(n) / "parts"
    appendix = parts / "_附录.md"
    pieces = sorted(
        glob.glob(str(parts / "_附录.part*.md")),
        key=lambda p: int(Path(p).name.split(".part")[1].split(".")[0]),
    )
    app_msg = ""
    if pieces:
        text = "\n\n".join(io.open(p, encoding="utf-8").read().replace("\r\n", "\n").strip("\n") for p in pieces) + "\n"
        appendix.write_text(text, encoding="utf-8", newline="\n")
        app_msg = "附录：%s ← %d 个分片，%d 字符" % (appendix.name, len(pieces), len(text))

    out_path = cfg.volume_outline_path(n)
    cmd = [
        sys.executable, str(ENGINE_DIR / "assemble_volume.py"),
        "--project", str(cfg.root), "--volume", str(n),
        "--out", str(out_path),
    ]
    if (parts / "_卷首.md").exists():
        cmd += ["--preamble", str(parts / "_卷首.md")]
    if (parts / "_幕信息.md").exists():
        cmd += ["--acts", str(parts / "_幕信息.md")]
    if appendix.exists():
        cmd += ["--appendix", str(appendix)]
    if a.dry_run:
        cmd.append("--dry-run")

    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run(cmd, cwd=str(cfg.root), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    asm_out = r.stdout.decode("utf-8", "replace").strip()

    fid_out = ""
    fid_json = {}
    fid_rc = 0
    arch_path = cfg.volume_arch_path(n)
    if arch_path.exists():
        fcmd = [sys.executable, str(ENGINE_DIR / "check_fidelity.py"), "--project", str(cfg.root), "--volume", str(n), "--json"]
        r2 = subprocess.run(fcmd, cwd=str(cfg.root), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        fid_rc = r2.returncode
        fid_raw = r2.stdout.decode("utf-8", "replace").strip()
        try:
            fid_json = json.loads(fid_raw)
        except Exception:
            fid_out = fid_raw

    fid_ok = (fid_rc == 0) and bool(fid_json.get("clean", True))
    overall_ok = (r.returncode == 0) and fid_ok
    exit_code = 0 if overall_ok else (r.returncode if r.returncode != 0 else (fid_rc if fid_rc != 0 else 2))

    if a.json:
        print(json.dumps({
            "ok": overall_ok,
            "assemble_exit": r.returncode,
            "fidelity_exit": fid_rc,
            "appendix": app_msg,
            "assemble_output": asm_out,
            "fidelity": fid_json,
        }, ensure_ascii=False, indent=1))
        sys.exit(exit_code)

    if app_msg:
        print(app_msg)
    print(asm_out)
    print("assemble exit", r.returncode)
    if fid_json:
        print("章位表对照：clean=%s｜告警=%s｜单句超限=%d｜迫使/使得=%d" % (
            fid_json.get("clean"), fid_json.get("stat"), fid_json.get("long_total", 0), fid_json.get("shi_total", 0)))
    elif fid_out:
        print("章位表对照：" + fid_out)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
