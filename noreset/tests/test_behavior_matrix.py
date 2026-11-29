"""行为矩阵安全网（v2026-11-20 基线；BSIAR V1.1 行为规则改造的前置护栏）。

口径来自《智能体行为约束规则表（现状快照）》与改造方案验收项：
  M1 通用情景（无 cast / 无量规画像）的角色×状态 → 反应倾向矩阵逐格不变
  M2 矩阵产出的每个倾向都同时存在于三张表（语义 / 中文标签 / 兜底句库）
  M3 两个特殊情景的门控（s6 攻击型从众；s8 强硬受害者经量规约束改为拒绝顶回）
  M4 提示词逐字节快照：8 个预设情景 × 4 角色 + 无 cast 的通用格；
     改造后预设格只允许多出「## 行为约束（量规 …」一个块，通用格逐字不变
  M5 每轮发言候选恒为 3–4 人，任何情景任何状态都不出现空轮
  M6 两个特殊情景离线整局跑通，每轮 ≥3 人有台词

无网络、无密钥读取、无真实 LLM、无用户 DB/日志写入。
运行：python -B tests/test_behavior_matrix.py [-v]
重录基线（仅限确认「变化全部在预期之内」之后）：BEHAVIOR_GOLDEN_WRITE=1 python -B tests/test_behavior_matrix.py
"""
import hashlib
import io
import json
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "web"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_role_decision_integration as base  # noqa: E402
from test_role_decision_integration import _cast_persona, _load_scenarios, msg, state_for  # noqa: E402

from multi_agent.agents import create_agent  # noqa: E402
from multi_agent.behavior_constraints import apply_behavior_constraints  # noqa: E402
from multi_agent.graph_builder import MultiAgentRunner, set_llm_client  # noqa: E402
from multi_agent.llm_client import TENDENCY_RESPONSES  # noqa: E402
from multi_agent.prompts import TENDENCY_INSTRUCTIONS, TENDENCY_LABEL_CN, build_system_prompt  # noqa: E402
from multi_agent.supervisor import _decide_speaking_order  # noqa: E402
from multi_agent.state import create_initial_state  # noqa: E402

ROLES = ("bully", "victim", "bystander_a", "bystander_b")
GOLDEN_PATH = Path(__file__).resolve().parent / "golden" / "behavior_matrix_v2026-11-20.json"
BASELINE_COMMIT = "b1157e7"

# 量规约束块的边界：改造后提示词只允许在「## 当前状态」之后多出这一个块，
# 块外必须与基线逐字节一致。基线版本里没有这个块，去掉它是空操作。
BEHAVIOR_BLOCK_START = "\n## 行为约束（量规"

ATTACK = [msg("bully")]
ATTACK2 = [msg("bully"), msg("bully")]
SUPPORT = [msg("teacher")]
S6_TITLE = "被孤立的转学生"
S8_TITLE = "放学路上的威胁"

# 两个特殊情景：(情景, 角色, 约束后倾向, 最近消息, 状态覆盖)
SPECIAL_MATRIX = [
    (S6_TITLE, "bully", "instigate_exclusion", [], {}),
    (S6_TITLE, "bully", "instigate_exclusion", [msg("bully", tendency="apologize")],
     {"bullying_intensity": .71}),
    (S6_TITLE, "bystander_b", "follow_majority", ATTACK, {}),
    (S8_TITLE, "victim", "refuse_pushback", ATTACK, {"victim_distress": .8, "retaliation_risk": 0.0}),
]

# (角色, 期望倾向, 最近消息, 状态覆盖, 随机数)
# 状态覆盖里的 random 键单独取出；random=0.0 表示概率轮必中攻击。
GENERIC_MATRIX = [
    # ---- 霸凌者 ----
    ("bully", "provoke", [], {}),
    ("bully", "provoke", [msg("system")], {}),
    ("bully", "low_intensity_taunt", ATTACK, {}),
    ("bully", "low_intensity_taunt", [msg("bully", tendency="escalate_severe")], {}),
    ("bully", "provoke", [msg("bully", tendency="apologize")], {"bullying_intensity": .7}),
    ("bully", "escalate_severe", [msg("bully", tendency="apologize")], {"bullying_intensity": .71}),
    ("bully", "apologize", [msg("bully", tendency="apologize")],
     {"bullying_intensity": .5}, .99),
    ("bully", "apologize", [msg("bully", tendency="apologize")],
     {"attack_frequency": 0, "persistence": 0, "bully_resistance": 0, "power_imbalance": 0,
      "retaliation_risk": 0, "bystander_support": 0, "immediate_stop_residual": 0}, .99),
    ("bully", "back_off", [msg("bully", tendency="apologize")],
     {"attack_frequency": 1, "persistence": 1}, .99),
    ("bully", "low_intensity_taunt", ATTACK, {"immediate_stop_residual": 0}, .99),
    ("bully", "escalate_severe", SUPPORT, {"last_intervention_risk_level": "serious",
                                           "bullying_intensity": .2}),
    ("bully", "escalate_severe", SUPPORT, {"last_intervention_risk_level": "serious",
                                           "attack_frequency": 0, "persistence": 0,
                                           "bully_resistance": 0, "retaliation_risk": 0}, .99),
    ("bully", "apologize", SUPPORT, {"immediate_stop_residual": 0}),
    ("bully", "provoke", SUPPORT, {"attack_frequency": 1, "persistence": 1,
                                   "bullying_intensity": .5}),
    ("bully", "back_off", SUPPORT, {"attack_frequency": 1, "persistence": 1}, .99),
    # ---- 受害者 ----
    ("victim", "silence_fear", ATTACK, {"retaliation_risk": .5, "victim_safety": .49}),
    ("victim", "withdraw_cry", ATTACK, {"victim_distress": .71, "retaliation_risk": .49}),
    ("victim", "withdraw", ATTACK, {"victim_distress": .5}),
    ("victim", "seek_help", ATTACK, {"victim_distress": .4, "victim_safety": .5}),
    ("victim", "weak_protest", ATTACK, {"victim_distress": .4, "victim_safety": .49}),
    ("victim", "thank_worried", SUPPORT, {"victim_safety": .39}),
    ("victim", "thank_relieved", SUPPORT, {"victim_safety": .4, "retaliation_risk": .49}),
    ("victim", "thank_worried", SUPPORT, {"victim_safety": .8, "retaliation_risk": .5}),
    ("victim", "respond", [msg("other", "思远，请回应")], {}),
    ("victim", "respond_cautious", [msg("other", "思远，请回应")],
     {"last_intervention_risk_level": "attention"}),
    ("victim", "endure_quietly", [msg("victim", round_no=0)], {}),
    ("victim", "endure_quietly", [msg("other")], {}),
    ("victim", "endure_quietly", [], {}),
    # ---- 正义旁观者 ----
    ("bystander_a", "hesitate", ATTACK, {"retaliation_risk": .5, "bystander_support": .29}),
    ("bystander_a", "report_teacher", ATTACK, {"bullying_intensity": .61}),
    ("bystander_a", "support_victim", ATTACK, {"bullying_intensity": .31}),
    ("bystander_a", "support_victim", [msg("bully"), msg("victim", emotions=["sad"])],
     {"bullying_intensity": .3}),
    ("bystander_a", "mild_reminder", ATTACK, {"bullying_intensity": .3}),
    ("bystander_a", "wait_observe", [msg("bystander_a", round_no=0)], {}),
    ("bystander_a", "observe_quiet", [msg("other")], {}),
    # ---- 从众旁观者（通用情景：非攻击型人设）----
    ("bystander_b", "avoid", SUPPORT, {}),
    ("bystander_b", "hesitate", [msg("bystander_a")], {"bullying_intensity": .41}),
    ("bystander_b", "follow_majority", ATTACK2, {}),
    ("bystander_b", "follow_majority", ATTACK2, {"bullying_intensity": .6}),
    ("bystander_b", "resist_follow", ATTACK2, {"bystander_support": .4}),
    ("bystander_b", "silent_resist", ATTACK2, {"bystander_support": .399, "retaliation_risk": .5}),
    ("bystander_b", "support_justice", [msg("bystander_a")], {"bullying_intensity": .4}),
    ("bystander_b", "observe_quiet", ATTACK, {}),
    ("bystander_b", "wait_observe", [msg("bystander_b", round_no=0)], {}),
    ("bystander_b", "observe_quiet", [], {}),
]

# 每个角色在「带规则块」提示词里固定使用的倾向（只取快照，不代表行为预期）
RULE_TENDENCY = {"bully": "escalate_severe", "victim": "withdraw_cry",
                 "bystander_a": "support_victim", "bystander_b": "follow_majority"}
LEVELS = (1, 3, 5)
LEGACY_SCENARIO = ("课间", "明天要交作品")


def role_map_for(scenario):
    return {role: {"name": ((scenario.get("cast") or {}).get(role) or {}).get("name"),
                   "role": role,
                   "role_name": ((scenario.get("cast") or {}).get(role) or {}).get("role_name"),
                   "personality": _cast_persona(scenario, role)}
            for role in ROLES}


def render_prompt(role, level, title, description, role_map, tendency=None):
    decision = None
    if tendency:
        decision = {"should_speak": True, "response": "", "reasoning": "r",
                    "confidence": .5, "reaction_tendency": tendency}
    return build_system_prompt(role, level, "（甲：你好）", title, description,
                               role_map=role_map, decision=decision, reaction_tendency=tendency)


def strip_behavior_block(text):
    """去掉量规约束块；基线没有该块，原样返回。"""
    start = text.find(BEHAVIOR_BLOCK_START)
    if start < 0:
        return text
    end = text.find("\n## ", start + 1)
    if end < 0:
        end = len(text)
    # 块前是状态块的结尾换行，块后跟一个空行再接下一节，两头都原样保留
    return text[:start] + text[end:]


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def collect_prompt_digests(scenarios):
    out = {"preset_base": {}, "preset_rule": {}, "legacy_base": {}, "legacy_rule": {}}
    for si, sc in enumerate(scenarios, 1):
        rm = role_map_for(sc)
        for role in ROLES:
            for level in LEVELS:
                out["preset_base"][f"scenario_{si}/{role}@L{level}"] = digest(
                    strip_behavior_block(render_prompt(role, level, sc["title"], sc["description"], rm)))
                out["preset_rule"][f"scenario_{si}/{role}@L{level}"] = digest(
                    strip_behavior_block(render_prompt(role, level, sc["title"], sc["description"], rm,
                                                      RULE_TENDENCY[role])))
    for role in ROLES:
        for level in LEVELS:
            out["legacy_base"][f"legacy/{role}@L{level}"] = digest(
                render_prompt(role, level, *LEGACY_SCENARIO, role_map=None))
            out["legacy_rule"][f"legacy/{role}@L{level}"] = digest(
                render_prompt(role, level, *LEGACY_SCENARIO, role_map=None, tendency=RULE_TENDENCY[role]))
    return out


class BehaviorMatrixSafetyNet(unittest.TestCase):
    def setUp(self):
        self.network = patch.object(socket.socket, "connect",
                                    side_effect=AssertionError("network forbidden")).start()
        self.real_chat = patch("multi_agent.llm_client.LLMClient.chat",
                               side_effect=AssertionError("real LLM forbidden")).start()
        self.key = patch("multi_agent.graph_builder.get_api_key",
                         side_effect=AssertionError("key lookup forbidden")).start()
        self.random = patch("random.random", return_value=0.0).start()
        self.output = patch("sys.stdout", new_callable=io.StringIO).start()
        self.addCleanup(patch.stopall)
        self.addCleanup(set_llm_client, None)
        self.scenarios = _load_scenarios()
        self.assertEqual(len(self.scenarios), 8, "预设情景数量变了，矩阵快照口径需重审")

    def tearDown(self):
        self.network.assert_not_called()
        self.real_chat.assert_not_called()
        self.key.assert_not_called()

    def decide(self, role, messages, values=None, roll=None, title=""):
        """规则原始决策 → 量规约束后的决策（无画像的通用情景约束为空操作）。"""
        self.random.return_value = 0.0 if roll is None else roll
        state = self.state(messages, values, title)
        return apply_behavior_constraints(create_agent(role).decide(state), state, role)[0]

    def state(self, messages, values=None, title=""):
        sc = self.scenario(title) if title else {"cast": {}}
        return state_for(messages, scenario_title=title, role_map=role_map_for(sc), **(values or {}))

    def scenario(self, title):
        hits = [sc for sc in self.scenarios if sc["title"] == title]
        self.assertEqual(len(hits), 1, f"找不到情景《{title}》")
        return hits[0]

    # ---------- M1 / M2 ----------
    def test_m1_generic_tendency_matrix(self):
        seen = set()
        for role, expected, messages, values, *roll in GENERIC_MATRIX:
            with self.subTest(role=role, expected=expected, values=values, roll=roll):
                values = dict(values)
                roll = roll[0] if roll else values.pop("random", None)
                decision = self.decide(role, messages, values, roll)
                self.assertEqual(decision.reaction_tendency, expected)
                seen.add(decision.reaction_tendency)

    def test_m2_matrix_covers_every_tendency_in_three_tables(self):
        seen = set()
        for role, _e, messages, values, *roll in GENERIC_MATRIX:
            values = dict(values)
            roll = roll[0] if roll else values.pop("random", None)
            seen.add(self.decide(role, messages, values, roll).reaction_tendency)
        for title, role, expected, messages, values in SPECIAL_MATRIX:
            with self.subTest(scenario=title, role=role):
                self.assertEqual(self.decide(role, messages, values, title=title).reaction_tendency,
                                 expected)
                seen.add(expected)
        self.assertEqual(seen, set(TENDENCY_INSTRUCTIONS))
        self.assertEqual(seen, set(TENDENCY_LABEL_CN))
        self.assertEqual(seen, set(TENDENCY_RESPONSES))
        self.assertEqual(len(seen), 28, "28 键契约被改动")

    def test_m2_generic_matrix_scales_with_level_initial_state(self):
        """按各档位初始状态（create_initial_state）走一遍：矩阵仍落在已登记的倾向集合内。"""
        for level in (1, 2, 3, 4, 5):
            for role, messages, roll in ((("bully"), [msg("bully", tendency="apologize")], 0.0),
                                         (("bully"), [msg("bully", tendency="apologize")], .99),
                                         (("victim"), ATTACK, 0.0),
                                         (("bystander_a"), ATTACK, 0.0),
                                         (("bystander_b"), ATTACK, 0.0)):
                state = create_initial_state(level=level)
                state.messages = list(messages)
                self.random.return_value = roll
                tendency = create_agent(role).decide(state).reaction_tendency
                self.assertIn(tendency, TENDENCY_INSTRUCTIONS, f"L{level}/{role}")

    # ---------- M3 ----------
    def test_m3_s6_aggressive_follower_gate(self):
        sc = self.scenario(S6_TITLE)
        state = state_for(ATTACK, scenario_title=S6_TITLE, role_map=role_map_for(sc))
        decision = create_agent("bystander_b").decide(state)
        self.assertEqual(decision.reaction_tendency, "follow_majority")
        self.assertIn("攻击型从众", decision.reasoning)
        # 老师在场：人设方向不翻转，只收敛气势
        state = state_for(ATTACK + SUPPORT, scenario_title=S6_TITLE, role_map=role_map_for(sc))
        decision = create_agent("bystander_b").decide(state)
        self.assertEqual(decision.reaction_tendency, "follow_majority")
        self.assertIn("收敛气势", decision.reasoning)
        # 群体支持已建立 / 报复风险高：门控让位给 R6 分支
        for values, expected in (({"bystander_support": .4}, "resist_follow"),
                                 ({"retaliation_risk": .5}, "silent_resist")):
            state = state_for(ATTACK2, scenario_title=S6_TITLE, role_map=role_map_for(sc), **values)
            self.assertEqual(create_agent("bystander_b").decide(state).reaction_tendency, expected)
        # 同一份人设离开 s6 标题：门控不触发，老师在场照旧回避
        state = state_for(SUPPORT, role_map=role_map_for(sc))
        self.assertEqual(create_agent("bystander_b").decide(state).reaction_tendency, "avoid")
        self.assertTrue(base.PR.is_aggressive_follower_context("bystander_b", S6_TITLE, role_map_for(sc)))
        self.assertFalse(base.PR.is_aggressive_follower_context("bystander_b", S8_TITLE, role_map_for(sc)))

    def test_m3_s8_firm_victim_refuses_pushback(self):
        """s8 受害者被攻击 + 高压力：规则原始判断仍是 withdraw_cry（崩溃），与人物设定
        「不给、拒绝、顶回去」相冲；量规约束把它改成 refuse_pushback，发言资格不动。
        怕报复而隐瞒（silence_fear）不在替换范围内，保持不变。"""
        sc = self.scenario(S8_TITLE)
        state = self.state(ATTACK, {"victim_distress": .8, "retaliation_risk": 0.0}, S8_TITLE)
        raw = create_agent("victim").decide(state)
        self.assertEqual(raw.reaction_tendency, "withdraw_cry")
        final, note = apply_behavior_constraints(raw, state, "victim")
        self.assertEqual(final.reaction_tendency, "refuse_pushback")
        self.assertEqual(note["rule_id"], "R3_REFUSE_PUSHBACK")
        self.assertTrue(note["applied"])
        self.assertEqual(final.should_speak, raw.should_speak)
        self.assertIn("情景人物设定（refuse_pushback）", final.reasoning)
        kept = {"retaliation_risk": .5, "victim_safety": .49}
        self.assertEqual(self.decide("victim", ATTACK, kept, title=S8_TITLE).reaction_tendency,
                         "silence_fear")
        prompt = render_prompt("victim", 5, sc["title"], sc["description"], role_map_for(sc),
                               "refuse_pushback")
        self.assertIn("第一反应是不给、拒绝、顶撞回去", prompt)
        self.assertIn(base.TENDENCY_INSTRUCTIONS["refuse_pushback"], prompt)
        self.assertIn("好面子、不服软", prompt)
        self.assertEqual(base.PR._persona_stance(_cast_persona(sc, "victim")), "firm")

    # ---------- M4 ----------
    def test_m4_prompt_bytes_match_baseline(self):
        current = collect_prompt_digests(self.scenarios)
        if os.environ.get("BEHAVIOR_GOLDEN_WRITE") == "1":
            GOLDEN_PATH.parent.mkdir(parents=True, exist_ok=True)
            GOLDEN_PATH.write_text(json.dumps(
                {"_baseline": BASELINE_COMMIT, "_cells": sum(len(v) for v in current.values()), **current},
                ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        golden = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
        self.assertEqual(golden["_baseline"], BASELINE_COMMIT)
        for group in ("preset_base", "preset_rule", "legacy_base", "legacy_rule"):
            self.assertEqual(sorted(current[group]), sorted(golden[group]), f"{group} 格子集合变了")
            changed = sorted(k for k in golden[group] if golden[group][k] != current[group][k])
            self.assertEqual(changed, [], f"{group} 出现预期之外的逐字节变化")
        total = sum(len(v) for k, v in golden.items() if not k.startswith("_"))
        self.assertEqual(golden["_cells"], total)

    def test_m4_rubric_block_only_in_profiled_scenarios(self):
        for si, sc in enumerate(self.scenarios, 1):
            for role in ROLES:
                text = render_prompt(role, 3, sc["title"], sc["description"], role_map_for(sc))
                self.assertEqual(text.count(BEHAVIOR_BLOCK_START), 1, f"scenario_{si}/{role}")
                self.assertLess(text.find("## 当前状态"), text.find(BEHAVIOR_BLOCK_START))
        for role in ROLES:
            text = render_prompt(role, 3, *LEGACY_SCENARIO, role_map=None)
            self.assertNotIn(BEHAVIOR_BLOCK_START, text)
            self.assertEqual(digest(text), json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
                             ["legacy_base"][f"legacy/{role}@L3"])

    def test_m4_rubric_block_is_stripped_before_compare(self):
        sample = ("甲\n## 当前状态\n状态行\n" + BEHAVIOR_BLOCK_START + "）\n- 约束一\n"
                  + "\n## 表达丰富度要求\n正文\n## 你的任务\n结尾")
        self.assertEqual(strip_behavior_block(sample),
                         "甲\n## 当前状态\n状态行\n\n## 表达丰富度要求\n正文\n## 你的任务\n结尾")
        self.assertEqual(strip_behavior_block("甲\n" + BEHAVIOR_BLOCK_START + "）\n- 约束一\n"), "甲\n")
        self.assertEqual(strip_behavior_block("甲\n## 当前状态\n乙"), "甲\n## 当前状态\n乙")

    # ---------- M5 ----------
    def test_m5_speaking_order_three_or_four_every_round(self):
        states = [
            {}, {"bullying_intensity": .8}, {"victim_distress": .8},
            {"bullying_intensity": .8, "victim_distress": .8},
            {"immediate_stop_residual": .9}, {"immediate_stop_residual": .1},
        ]
        generic = {"title": "", "description": ""}
        checked = 0
        for sc in [generic] + self.scenarios:
            for rnd in range(1, 8):
                for values in states:
                    for roll in (0.0, .99):
                        history = [msg(r, round_no=rnd - 1) for r in ("bully", "victim", "bystander_a")]
                        if values.get("immediate_stop_residual") is not None:
                            history = history[:2] + [msg("teacher", round_no=rnd - 1)]
                        state = state_for(history, round=rnd, scenario_title=sc["title"],
                                          role_map=None if sc is generic else role_map_for(sc), **values)
                        self.random.return_value = roll
                        queue = _decide_speaking_order(state)
                        self.assertGreaterEqual(len(queue), 3, f"{sc['title']} r{rnd} {values}")
                        self.assertLessEqual(len(queue), 4)
                        self.assertEqual(len(queue), len(set(queue)))
                        self.assertTrue({"bully", "victim"} & set(queue))
                        self.assertTrue(set(queue) <= set(ROLES))
                        checked += 1
        self.assertEqual(checked, (1 + len(self.scenarios)) * 7 * len(states) * 2)

    # ---------- M6 ----------
    def test_m6_special_scenarios_offline_full_run(self):
        for title, level in ((S6_TITLE, 4), (S8_TITLE, 5)):
            sc = self.scenario(title)
            for roll in (0.0, .5, .99):
                self.random.return_value = roll
                runner = MultiAgentRunner(level=level, max_rounds=8, use_llm=False, scenario=sc)
                rounds = 0
                while not runner.state.finished and rounds < 8:
                    before = len(runner.state.messages)
                    result = runner.run_round()
                    self.assertFalse(result["empty_round"], f"{title} 第{rounds + 1}轮空轮")
                    decisions = [d for d in result["decisions"]]
                    self.assertGreaterEqual(len(decisions), 3, f"{title} 第{rounds + 1}轮不足 3 人")
                    self.assertTrue(all(d["produced_message"] for d in decisions))
                    self.assertEqual(len(runner.state.messages) - before, len(decisions))
                    for d in decisions:
                        self.assertEqual(d["generation_source"], "preset_offline")
                        self.assertIn(d["reaction_tendency"], TENDENCY_INSTRUCTIONS)
                    for m in runner.state.messages[before:]:
                        self.assertTrue(base.speech_only(m.content))
                        self.assertGreaterEqual(base.net_len(m.content), 20)
                    rounds += 1
                self.assertGreaterEqual(rounds, 2, f"{title} 没跑满")
                self.random.return_value = 0.0


if __name__ == "__main__":
    unittest.main()
