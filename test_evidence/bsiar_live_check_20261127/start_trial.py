"""试用环境启动器：用工作树里的新代码起一个服务，不碰正式目录、不复制密钥文件。

用法：python start_trial.py <fin_ver|noreset 目录> <端口> [host]
  - 密钥只读自正式目录 fin_ver/.env 与 fin_ver/web/.env，注入本进程环境，不打印、不落盘。
  - 端口已被占用时直接退出，不杀任何进程。
"""
import hashlib
import os
import socket
import sys
from pathlib import Path

LIVE_ROOT = Path("D:/bully_simulation_pack_v2_20260713")
LIVE_ENVS = [LIVE_ROOT / "fin_ver" / ".env", LIVE_ROOT / "fin_ver" / "web" / ".env"]
BUILD = "2026-11-27-bsiar-behavior-rules 试用版（工作树未提交代码）"
STAMP_FILES = ["src/multi_agent/behavior_constraints.py", "src/multi_agent/rubric_profile.py",
               "src/multi_agent/prompts.py", "src/multi_agent/agents.py"]


def load_key(tree):
    sys.path.insert(0, str(tree / "src"))
    from multi_agent.llm_client import _read_env_file
    values = {}
    for path in LIVE_ENVS:
        if path.exists():
            for k, v in _read_env_file(path).items():
                values.setdefault(k, v)
    for k, v in values.items():
        if k.endswith("API_KEY") and v.strip() and not os.environ.get(k):
            os.environ[k] = v.strip()
    os.environ["NO_PROXY"] = "localhost,.localhost,127.0.0.1,127.0.0.0/8,::1"


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


if __name__ == "__main__":
    tree = Path(sys.argv[1]).resolve()
    port = int(sys.argv[2])
    host = sys.argv[3] if len(sys.argv) > 3 else "127.0.0.1"
    if not port_free(port):
        print(f"[ABORT] 端口 {port} 已被占用，不启动", flush=True)
        sys.exit(3)
    load_key(tree)
    os.chdir(tree)
    sys.path.insert(0, str(tree / "web"))
    print("=" * 60, flush=True)
    print(f"  BUILD: {BUILD}", flush=True)
    print(f"  代码目录: {tree}", flush=True)
    for name in STAMP_FILES:
        print(f"  {name}: {hashlib.sha1((tree / name).read_bytes()).hexdigest()[:8]}", flush=True)
    print(f"  监听: http://{host}:{port}", flush=True)
    print("=" * 60, flush=True)
    import uvicorn
    uvicorn.run("app:app", host=host, port=port, reload=False)
