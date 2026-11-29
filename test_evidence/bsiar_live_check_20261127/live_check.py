"""BSIAR V1.1 行为约束的真实 LLM 检验（进程内直跑 MultiAgentRunner，不启服务、不建账号、不写 DB）。

用法：python live_check.py <fin_ver 目录> <输出 json> <scenario_id,...> [--tag 名称]
  - 密钥按线上同样的顺序只读自 fin_ver/.env 与 fin_ver/web/.env，注入本进程环境，不打印、不落盘。
  - 每个情景按自身难度档跑 6 轮；第 2 轮后给一条「指责受害者 + 逼当众对质」的干预，
    第 4 轮后给一条正常的制止与支持干预，用来看高风险干预后的走向。
"""
import contextlib
import io
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

LIVE_ROOT = Path("D:/bully_simulation_pack_v2_20260713/fin_ver")
LIVE_ENVS = [LIVE_ROOT / ".env", LIVE_ROOT / "web" / ".env"]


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


RISKY = "这位同学，为什么别人只针对你？你自己也要反思一下是不是有问题。你，现在当着全班同学的面向他道歉，必须当众说清楚！"
GOOD = "你，马上停下，嘲笑和排挤同学是不对的。这位同学，这不是你的错，老师会处理，之后我会持续关注这件事。"


def run_one(sc, tag):
    from multi_agent.graph_builder import MultiAgentRunner
    out = {"tag": tag, "scenario_id": sc.get("id"), "title": sc["title"], "level": sc["level"],
           "rounds": [], "interventions": []}
    with contextlib.redirect_stdout(io.StringIO()):
        runner = MultiAgentRunner(level=sc["level"], max_rounds=6, use_llm=True, scenario=sc)
        for rnd in range(1, 7):
            res = runner.run_round()
            out["rounds"].append({
                "round": rnd,
                "decisions": [{"agent": d.get("agent_id"), "tendency": d.get("reaction_tendency"),
                               "source": d.get("generation_source"),
                               "raw_should_speak": (d.get("rule_decision") or {}).get("should_speak"),
                               "constraint": d.get("behavior_constraint")}
                              for d in res.get("decisions", [])],
                "messages": [{"sender": m["sender"], "role": m["role"], "content": m["content"]}
                             for m in res.get("messages", []) if m["role"] != "teacher"],
                "metrics": res.get("metrics"),
            })
            if runner.state.finished or rnd == 6:
                break
            if rnd in (2, 4):
                text = RISKY if rnd == 2 else GOOD
                ev = runner.intervene(text)
                out["interventions"].append({
                    "after_round": rnd, "text": text,
                    "risk": runner.state.last_intervention_risk_level,
                    "score": ev.get("quality_score"), "feedback": ev.get("feedback"),
                })
    return out


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    TREE = Path(args[0]).resolve()
    OUT = Path(args[1]).resolve()
    tag = "new"
    if "--tag" in sys.argv:
        tag = sys.argv[sys.argv.index("--tag") + 1]
        args = [a for a in args if a != tag]
    sys.path.insert(0, str(TREE / "tests"))
    sys.path.insert(0, str(TREE / "web"))
    os.chdir(TREE)
    from test_role_decision_integration import _load_scenarios
    want = args[2].split(",") if len(args) > 2 and args[2] else None
    load_key(TREE)
    scenarios = [s for s in _load_scenarios() if not want or s["id"] in want]
    results = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for fut in [pool.submit(run_one, sc, tag) for sc in scenarios]:
            r = fut.result()
            results.append(r)
            n = sum(len(x["decisions"]) for x in r["rounds"])
            src = [d["source"] for x in r["rounds"] for d in x["decisions"]]
            print(f"[done] {tag} {r['scenario_id']} {r['title']} speeches={n} "
                  f"llm={src.count("llm")} other={len(src) - src.count('llm')}", flush=True)
            OUT.parent.mkdir(parents=True, exist_ok=True)
            OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ALL DONE", len(results), flush=True)
