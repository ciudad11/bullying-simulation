"""把一局真实会话的台词与评分原样回放进状态引擎，输出每轮后的欺凌强度/受害者压力。

用法：python replay_issue2.py <fin_ver 目录> <session_log.json> [--scale 倍数] [--mom 频率系数,严重度系数] [--extra 追加轮数]
  --scale  把 D1/D3 对攻击频率/严重度/持续性的单次上限整体乘以该倍数（默认 1 = 用目录里的 yaml）
  --mom    覆盖制止残余观察效应的两个系数
  --extra  日志结束后追加几轮「霸凌者不攻击、教师不干预」的轮次，用受害者和旁观者的安静台词回放
台词带来的敌意/支持分、教师干预的维度分与风险标记都取自日志，不调用 LLM；
只有状态转移规则与配置来自被测代码，所以前后差异只反映规则/参数的变化。
"""
import argparse
import contextlib
import copy
import io
import json
import sys
from pathlib import Path

ap = argparse.ArgumentParser()
ap.add_argument("tree")
ap.add_argument("log")
ap.add_argument("--scale", type=float, default=1.0)
ap.add_argument("--mom", default="")
ap.add_argument("--extra", type=int, default=0)
ARGS = ap.parse_args()
TREE = Path(ARGS.tree).resolve()
LOG = Path(ARGS.log).resolve()
sys.path.insert(0, str(TREE / "src"))
sys.path.insert(0, str(TREE / "web"))

for name in list(sys.modules):
    if name == "multi_agent" or name.startswith("multi_agent."):
        del sys.modules[name]


def replay():
    from session_manager import load_config
    from multi_agent import intervention_expert as ie
    from multi_agent.evaluator_node import _evaluator_logic
    from multi_agent.graph_builder import MultiAgentRunner
    from multi_agent.state import Message

    d = json.loads(LOG.read_text(encoding="utf-8"))
    assessments = {i["round"]: i["assessment"] for i in d["interventions"]}
    texts = {i["round"]: i["content"] for i in d["interventions"]}
    # 运行时每条消息带 decision.reaction_tendency（是否算「攻击」全看它），日志里没有，按决策日志补回
    tend = {(e.get("round"), e.get("agent_id")): e.get("reaction_tendency") for e in d["decision_log"]}

    def fake_assess(self, state, content, assessment_id):
        a = assessments[state.round]
        dims = {k: ie.DimensionAssessment(**v) for k, v in a["dimensions"].items()}
        return ie.InterventionAssessment(
            assessment_id=assessment_id, status=a["status"],
            raw_mean_score_100=a["raw_mean_score_100"],
            final_quality_score_100=a["final_quality_score_100"],
            risk_cap_applied=a["risk_cap_applied"], risk_level=a["risk_level"],
            rated_dimension_count=a["rated_dimension_count"],
            no_observable_count=a["no_observable_count"], dimensions=dims,
            risk_assessment=a.get("risk_assessment") or {}, context_profile=a.get("context_profile") or {},
            strategy_profile=a.get("strategy_profile") or {}, summary=a.get("summary", ""),
            meaningless=a.get("meaningless", False))

    ie.InterventionExpertAgent.assess = fake_assess
    config = copy.deepcopy(load_config())
    for dim in ("D1", "D3"):
        for k, v in config["dimension_effect"][dim].items():
            config["dimension_effect"][dim][k] = round(v * ARGS.scale, 4)
    if ARGS.mom:
        f, s = (float(x) for x in ARGS.mom.split(","))
        config["observed_stop_momentum"] = {"attack_frequency": f, "attack_severity": s}
    with contextlib.redirect_stdout(io.StringIO()):
        runner = MultiAgentRunner(level=d["level"], max_rounds=40, use_llm=False, scenario=d["scenario"],
                                  config=config)
        st = runner.state
        rounds = sorted({m["round"] for m in d["messages"] if m["role"] != "teacher" and m.get("round")})
        rows = [("init", st.bullying_intensity, st.victim_distress, st.attack_frequency)]
        for rnd in rounds:
            st.round = rnd
            for m in d["messages"]:
                if m.get("round") == rnd and m["role"] != "teacher":
                    st.add_message(Message(sender_id=m["role"], sender_name=m["sender"], role=m["role"],
                                           content=m["content"], timestamp=m["timestamp"], round=rnd,
                                           decision={"reaction_tendency": tend.get((rnd, m["role"]))}))
            _evaluator_logic(st)
            rows.append((f"r{rnd} 轮末", st.bullying_intensity, st.victim_distress, st.attack_frequency))
            if rnd in texts:
                runner.intervene(texts[rnd])
                rows.append((f"r{rnd} 干预后", st.bullying_intensity, st.victim_distress, st.attack_frequency))
        last = rounds[-1]
        calm = [m for m in d["messages"] if m.get("round") == last and m["role"] != "bully" and m["role"] != "teacher"]
        for rnd in range(last + 1, last + 1 + ARGS.extra):
            st.round = rnd
            for m in calm:
                st.add_message(Message(sender_id=m["role"], sender_name=m["sender"], role=m["role"],
                                       content=m["content"], timestamp=m["timestamp"], round=rnd,
                                       decision={"reaction_tendency": tend.get((last, m["role"]))}))
            _evaluator_logic(st)
            rows.append((f"r{rnd} 轮末(安静)", st.bullying_intensity, st.victim_distress, st.attack_frequency))
    return rows


rows = replay()
logged = [0.30, 0.2697, 0.2697, 0.2358, 0.2358, 0.2025, 0.2025, 0.2025, 0.2025]
print(f"{'节点':<10}{'欺凌强度':>8}{'攻击频率':>8}{'受害者压力':>10}")
for name, b, v, f in rows:
    print(f"{name:<12}{b:>8.1%}{f:>8.1%}{v:>10.1%}")
print("B 序列:", [b for _, b, _, _ in rows])
