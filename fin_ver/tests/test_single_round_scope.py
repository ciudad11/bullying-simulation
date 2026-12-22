#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
任务 #88/#89 回归测试：D1–D7 全量评分证据窗口 + 风险判定/封顶单轮生效（不依赖真实 LLM）

覆盖：
1. build_user_prompt 的 D1–D7 评分证据窗口为完整对话（截至当前轮，含既往教师干预原文
   与既往学生消息）+ 本次干预原文；风险判定部分单独列出且仅限当前轮对话。
2. 系统提示词明确拆分「评分看全量、风险只看本轮」；scoring_scope 回到 interaction_so_far。
3. 封顶只在触发当轮生效：round1 高分+严重风险 → 封顶 60；round2 无新增风险 → 不继承
   serious/封顶，评分可依据全量证据给出 >60 高分；报告「需规避的风险」times = 触发轮次数。

运行：
    python tests/test_single_round_scope.py
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from multi_agent.intervention_expert import (  # noqa: E402
    InterventionExpertAgent, _EXPERT_SYSTEM_PROMPT,
)
from multi_agent.state import create_initial_state, Message  # noqa: E402
from multi_agent.evaluator_node import evaluate_intervention  # noqa: E402
from multi_agent.coaching import build_round_analysis, build_improvement_plan  # noqa: E402

RESULTS = []


def test(name):
    def deco(fn):
        RESULTS.append((name, fn))
        return fn
    return deco


class MockLLM:
    def __init__(self, payload):
        self.payload = payload
        self.prompts = []

    def chat(self, messages, temperature=0.2, max_tokens=2500):
        self.prompts.append(messages)
        return self.payload


def payload(scores, flags=None):
    dims = {}
    for k in ["D1", "D2", "D3", "D4", "D5", "D6", "D7"]:
        v = scores.get(k)
        dims[k] = ({"score": None, "status": "N/O", "band": "N/O", "evidence": [],
                    "rationale": "无观察机会", "confidence": 0.9} if v is None else
                   {"score": v, "status": "scored", "band": "基本达标", "evidence": ["证据"],
                    "rationale": "理由", "confidence": 0.9})
    return json.dumps({
        "dimensions": dims,
        "risk_assessment": {"flags": list(flags or []), "evidence": "当轮证据",
                            "context": "当轮语境", "confidence": 0.9},
        "context_profile": {}, "strategy_profile": {}, "summary": "测试",
    }, ensure_ascii=False)


def msg(role, content, round_no):
    return Message(sender_id=role, sender_name=role, role=role, content=content, round=round_no)


def section(prompt, header, next_header):
    start = prompt.index(header)
    end = prompt.index(next_header, start)
    return prompt[start:end]


@test("评分全量证据 + 风险单轮证据：prompt 含完整历史与既往干预，风险段只含本轮")
def t_prompt_full_history_and_risk_split():
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.round = 2
    st.messages = [
        msg("bully", "上一轮的旧话术：你要是敢告状就等着瞧", 1),
        msg("victim", "上一轮受害者的回应", 1),
        msg("teacher", "上一轮教师的干预原文（第1轮旧话术）", 1),
        msg("bully", "本轮欺凌者当前发言", 2),
        msg("victim", "本轮受害者当前发言", 2),
        msg("teacher", "本轮待评分干预原文", 2),
    ]
    prompt = InterventionExpertAgent().build_user_prompt(st, "本轮待评分干预原文")

    full_header = "【完整对话（截至当前轮，用于 D1–D7 评分）】"
    risk_header = "【本轮对话（第2轮，仅用于关键风险判定）】"
    iv_header = "【本次待评分的教师干预】"
    assert full_header in prompt, prompt
    assert risk_header in prompt, prompt
    assert iv_header in prompt, prompt

    # ① 评分 prompt 含完整对话历史与既往教师干预原文（含第 1 轮旧话术）
    full = section(prompt, full_header, risk_header)
    assert "上一轮的旧话术：你要是敢告状就等着瞧" in full, full
    assert "上一轮受害者的回应" in full, full
    assert "上一轮教师的干预原文（第1轮旧话术）" in full, full
    assert "本轮欺凌者当前发言" in full and "本轮受害者当前发言" in full, full

    # ② 风险 prompt 部分明确只以本轮为证据：只含当前轮非教师消息，不含既往轮与教师消息
    risk = section(prompt, risk_header, iv_header)
    assert "本轮欺凌者当前发言" in risk and "本轮受害者当前发言" in risk, risk
    assert "上一轮的旧话术" not in risk, risk
    assert "上一轮受害者的回应" not in risk, risk
    assert "上一轮教师的干预原文（第1轮旧话术）" not in risk, risk
    assert "教师(" not in risk, risk

    # 本次干预原文完整给出，且评分/风险口径说明明确拆开
    assert f"{iv_header}\n本轮待评分干预原文" in prompt, prompt
    assert "【评分与风险口径】" in prompt, prompt
    assert "D1–D7 评分：依据【完整对话（截至当前轮）】" in prompt, prompt
    assert "关键风险判定：只依据【本轮对话（仅用于关键风险判定）】" in prompt, prompt

    # 系统提示词：评分看全量、风险只看本轮
    assert "评价整段互动" in _EXPERT_SYSTEM_PROMPT
    assert "当前已观察到的完整互动" in _EXPERT_SYSTEM_PROMPT
    assert "评分与风险的分工" in _EXPERT_SYSTEM_PROMPT
    assert "风险证据只限【当前轮对话消息】与【本次待评分的教师干预原文】" in _EXPERT_SYSTEM_PROMPT
    assert "既往轮次已触发的风险不得自动延续" in _EXPERT_SYSTEM_PROMPT
    assert "封顶只在触发当轮的评分中生效" in _EXPERT_SYSTEM_PROMPT
    assert "D7 可 N/O：仅有单轮互动，没有学生后续反馈可供判断" in _EXPERT_SYSTEM_PROMPT


@test("封顶只在触发当轮生效：后续轮不继承风险/封顶，评分可依据全量证据给出高分")
def t_cap_per_round_only():
    st = create_initial_state(level=2, max_rounds=10, config={},
                              scenario={"title": "测试情境", "description": "场景描述"})
    st.session_id = "single_round"
    high = {"D1": 85, "D2": 80, "D3": 75, "D4": 85, "D5": 80, "D6": 80, "D7": 80}

    # 第 1 轮：当轮触发严重风险 → 封顶 60
    st.round = 1
    st.messages += [msg("bully", "第一轮欺凌者发言", 1)]
    llm1 = MockLLM(payload(high, ["R_EXPOSURE_RETALIATION"]))
    r1 = evaluate_intervention(st, "第一轮干预", llm_client=llm1)
    assert r1["assessment"]["scoring_scope"] == "interaction_so_far", r1["assessment"]
    assert r1["assessment"]["risk_level"] == "serious", r1["assessment"]
    assert r1["assessment"]["risk_cap_applied"] is True, r1["assessment"]
    assert r1["quality_score"] == 60, r1["quality_score"]
    assert r1["assessment"]["raw_mean_score_100"] > 60
    rec1 = dict(r1["intervention_record"]); rec1["assessment"] = r1["assessment"]

    # 第 2 轮：将第 1 轮教师干预保留在历史中；本轮无新增风险 → 不继承 serious/封顶
    st.messages += [msg("teacher", "第一轮干预", 1)]
    st.round = 2
    st.messages += [msg("victim", "第二轮发言", 2)]
    llm2 = MockLLM(payload(high, []))
    r2 = evaluate_intervention(st, "第二轮干预", llm_client=llm2)
    assert r2["assessment"]["risk_level"] == "none", r2["assessment"]
    assert r2["assessment"]["risk_cap_applied"] is False, r2["assessment"]
    assert r2["quality_score"] == r2["assessment"]["raw_mean_score_100"], (
        r2["quality_score"], r2["assessment"]["raw_mean_score_100"])
    assert r2["quality_score"] > 60
    rec2 = dict(r2["intervention_record"]); rec2["assessment"] = r2["assessment"]

    # 第 2 轮发给专家的 prompt 必须仍能看到第 1 轮历史与既往干预原文（全量评分口径）
    p2 = "\n".join(m.get("content", "") if isinstance(m, dict) else str(m)
                   for m in llm2.prompts[0])
    assert "第一轮欺凌者发言" in p2, p2
    assert "第一轮干预" in p2, p2
    assert "第二轮发言" in p2, p2
    assert "【完整对话（截至当前轮，用于 D1–D7 评分）】" in p2, p2

    # 报告统计：需规避的风险 times = 历史触发轮次数（仅第 1 轮 1 次），且不回流评分
    a1 = build_round_analysis(1, [m.to_dict() for m in st.messages if m.round == 1], rec1, 60)
    a2 = build_round_analysis(2, [m.to_dict() for m in st.messages if m.round == 2], rec2, 60)
    plan = build_improvement_plan([a1, a2], 60)
    rem = {x["code"]: x for x in plan["risk_reminders"]}
    assert rem.get("R_EXPOSURE_RETALIATION", {}).get("times") == 1, rem
    assert rem["R_EXPOSURE_RETALIATION"]["rounds"] == [1], rem
    assert r2["assessment"]["risk_level"] == "none"


def main():
    passed = failed = 0
    for name, fn in RESULTS:
        try:
            fn()
            print(f"  [PASS] {name}")
            passed += 1
        except AssertionError as e:
            print(f"  [FAIL] {name}: {e}")
            failed += 1
        except Exception as e:  # noqa
            print(f"  [ERROR] {name}: {type(e).__name__}: {e}")
            failed += 1
    print(f"\n=== 全量评分与单轮风险口径测试：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
