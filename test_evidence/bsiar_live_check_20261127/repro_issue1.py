"""复现问题 1：用真实 LLM 重放日志里某一轮某个角色的生成调用（走运行时同一条链路）。

用法：python repro_issue1.py <fin_ver 目录> <session_log.json> [--agent victim] [--round 5] [--n 12]
  - 按日志重建对话与内部状态（取该轮之前的快照），再调用 supervisor._agent_logic。
  - 密钥只读自正式目录 .env，注入本进程环境，不打印、不落盘。
"""
import argparse
import contextlib
import copy
import io
import json
import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from start_trial import load_key  # noqa: E402

DRIFT = re.compile(r"巷子|小巷|胡同|路口|校门口|校门|路上|半路|回家路上|放学路上|堵你|堵人|拦你|截住|校外")

ap = argparse.ArgumentParser()
ap.add_argument("tree")
ap.add_argument("log")
ap.add_argument("--agent", default="victim")
ap.add_argument("--round", type=int, default=5)
ap.add_argument("--n", type=int, default=12)
ap.add_argument("--out", default="")
ap.add_argument("--variant", default="base", choices=["base", "label", "block", "both"])
NEW_LABEL = "道谢但仍有顾虑"
BLOCK_LINE = ("- 你的担心只落在眼前这件事上：老师问到「以后」「万一」，也只谈这个场景里已经发生的事，"
              "不设想之后在别的时间、别的地方再被为难——那是没发生、也超出上面上限的情形")
ARGS = ap.parse_args()
ARGS.out = str(Path(ARGS.out).resolve()) if ARGS.out else ""
TREE = Path(ARGS.tree).resolve()
LOG = Path(ARGS.log)
sys.path.insert(0, str(TREE / "src"))
sys.path.insert(0, str(TREE / "web"))
os.chdir(TREE)
for name in list(sys.modules):
    if name == "multi_agent" or name.startswith("multi_agent."):
        del sys.modules[name]


def build_state():
    from session_manager import load_config
    from multi_agent.graph_builder import MultiAgentRunner
    from multi_agent.state import Message

    d = json.loads(LOG.read_text(encoding="utf-8"))
    with contextlib.redirect_stdout(io.StringIO()):
        runner = MultiAgentRunner(level=d["level"], max_rounds=40, use_llm=False,
                                  scenario=d["scenario"], config=load_config())
    st = runner.state
    # 运行时每条消息带 decision.reaction_tendency（是否算「攻击」全看它），日志里没有，按决策日志补回
    tend = {(e.get("round"), e.get("agent_id")): e.get("reaction_tendency") for e in d["decision_log"]}
    for m in d["messages"]:
        if not m.get("round") or m["round"] >= ARGS.round:
            continue
        st.add_message(Message(sender_id=m["role"], sender_name=m["sender"], role=m["role"],
                               content=m["content"], timestamp=m["timestamp"], round=m["round"],
                               decision={"reaction_tendency": tend.get((m["round"], m["role"]))}))
    snap = [h for h in d["internal_state_history"] if h.get("round") == ARGS.round - 1][-1]
    for k, v in snap.items():
        if k != "round" and isinstance(v, (int, float)) and hasattr(st, k):
            setattr(st, k, v)
    st.round = ARGS.round
    return st


def main():
    from multi_agent.llm_client import LLMClient
    from multi_agent import prompts
    from multi_agent.supervisor import _agent_logic
    from multi_agent.llm_client import get_api_key

    load_key(TREE)
    base = build_state()
    if ARGS.variant in ("label", "both"):
        prompts.TENDENCY_LABEL_CN["thank_worried"] = NEW_LABEL
    if ARGS.variant in ("block", "both"):
        _orig = prompts.build_behavior_block

        def _with_line(agent_id, scenario_title=""):
            text = _orig(agent_id, scenario_title)
            if agent_id == "victim" and text:
                text = text.rstrip() + chr(10) + BLOCK_LINE + chr(10)
            return text
        prompts.build_behavior_block = _with_line
        import multi_agent.supervisor as sup
        if hasattr(sup, "build_behavior_block"):
            sup.build_behavior_block = _with_line
    client = LLMClient(get_api_key())
    hits, samples = 0, []
    for i in range(ARGS.n):
        st = copy.deepcopy(base)
        st.speaking_queue = [ARGS.agent]
        with contextlib.redirect_stdout(io.StringIO()):
            out = _agent_logic(st, ARGS.agent, llm_client=client, use_llm=True)
        text = out.get("agent_response")
        text = text if isinstance(text, str) else (text.get("content") if isinstance(text, dict) else str(text))
        drift = DRIFT.search(text or "")
        hits += bool(drift)
        samples.append({"i": i, "drift": drift.group(0) if drift else "", "text": text})
        print(f"[{i + 1:02d}] {'偏移' if drift else '正常'} | {text}")
    print(f"\n汇总: prompts={hashlib8(prompts)} 角色={ARGS.agent} 轮次={ARGS.round} "
          f"样本={ARGS.n} 偏移={hits} 变体={ARGS.variant}")
    if ARGS.out:
        Path(ARGS.out).write_text(json.dumps(samples, ensure_ascii=False, indent=1), encoding="utf-8")


def hashlib8(mod):
    import hashlib
    p = Path(mod.__file__)
    return hashlib.sha1(p.read_bytes()).hexdigest()[:8]


main()
